"""Spain law review command line (docs/spain-ai-law-review-plan.md §8.1).

Offline demonstration (no network, no paid calls; models, live checks and the lawyer are SIMULATED):

    uv run --no-sync python -m despatch.audit.es fixture
    uv run --no-sync python -m despatch.audit.es fixture --out site/es-ley   # watermarked, into site/es-ley/data/

Live run: one explicit launch command, given by a human once they have confirmed it (``plan --live`` shows what
it would do, offline). It checks the date, the pinned models, the prices and the budget sign-off before any
network call; stage 7 waits for the CSV signed by the reviewing lawyer:

    uv run --no-sync python -m despatch.audit.es run --live --as-of 20261210
    uv run --no-sync python -m despatch.audit.es sign-review --csv <filled.csv> --run-id mvp-20261210 --signed-by AB
    uv run --no-sync python -m despatch.audit.es run --live --as-of 20261210 --review-csv <filled.csv>

If the review took longer than the 24 h freshness window (G2), re-check the signed evidence without touching the
signed records and without any model call; only content-identical evidence is attested, anything else fails
closed and needs a normal rerun and a new review:

    uv run --no-sync python -m despatch.audit.es reverify --live --as-of 20261210

Single stages: ``ingest | detect | read | sceptic | verify | final | review`` take the same options as ``run``.
``status`` and ``ledger`` read a run; ``export`` is the standalone site export (``export --help``).

Exit codes: 0 done, 2 refused (gate, mode or input), 3 waiting (incomplete items to retry, or human review),
1 a stage crashed (recorded; rerunning resumes).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

from . import pipeline as P

EXIT_OK, EXIT_FAILED, EXIT_REFUSED, EXIT_WAITING = 0, 1, 2, 3


def _log(msg: str) -> None:
    print(f"[audit-es] {msg}", file=sys.stderr, flush=True)


def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, default=str))


def _mode_args(p: argparse.ArgumentParser, *, required: bool = True) -> None:
    mode = p.add_mutually_exclusive_group(required=required)
    mode.add_argument("--fixture", dest="mode", action="store_const", const="fixture",
                      help="offline demonstration over recorded fixtures (simulated models, live checks and review)")
    mode.add_argument("--live", dest="mode", action="store_const", const="live",
                      help="the real run against BOE, AEAT and paid model APIs (needs --as-of)")
    p.add_argument("--as-of", help="audit date D, YYYYMMDD (live: required; fixture: pinned to the corpus)")
    p.add_argument("--run-id", help="run ID (default: fixture-<as_of> or mvp-<as_of>)")
    p.add_argument("--db", type=Path, help="audit database (default: per mode, never shared)")
    p.add_argument("--site", type=Path, help="site output (live default: site/es-ley -> site/es-ley/data/)")
    p.add_argument("--root", type=Path, help="fixture only: directory for the fixture database and site")
    p.add_argument("--budget-override", action="store_true",
                   help="live only: allow up to 1.5x AUDIT_BUDGET_USD; needs --signoff-by and --signoff-reason")
    p.add_argument("--signoff-by", help="initials of whoever signs off the budget override")
    p.add_argument("--signoff-reason", help="why the budget override is needed")


def _run_args(p: argparse.ArgumentParser) -> None:
    _mode_args(p)
    p.add_argument("--review-csv", type=Path, help="live only: the review CSV signed by the reviewing lawyer")


def build_config(args: argparse.Namespace) -> P.RunConfig:
    if args.mode == "fixture":
        for flag in ("budget_override", "review_csv", "signoff_by", "signoff_reason"):
            if getattr(args, flag, None):
                raise P.PipelineError(f"--{flag.replace('_', '-')} is for live runs; a fixture run simulates it")
        if args.as_of and args.as_of != P.FIXTURE_AS_OF:
            raise P.PipelineError(f"the fixture corpus is pinned to {P.FIXTURE_AS_OF}")
        root = args.root
        cfg = P.fixture_config(root=root, run_id=args.run_id)
        if args.db or args.site:
            cfg = replace(cfg, db_path=args.db or cfg.db_path, site_dir=args.site or cfg.site_dir)
        return cfg
    if args.root:
        raise P.PipelineError("--root is for fixture runs; live runs take --db and --site")
    if not args.as_of:
        raise P.PipelineError("a live run needs --as-of YYYYMMDD")
    options = {}
    if args.budget_override:
        if not (args.signoff_by and args.signoff_reason):
            raise P.PipelineError("--budget-override needs --signoff-by <initials> and --signoff-reason <text> (§5.2)")
        options["budget_signoff"] = {"by": args.signoff_by, "reason": args.signoff_reason}
    return P.live_config(as_of=args.as_of, run_id=args.run_id, db_path=args.db, site_dir=args.site,
                         review_csv=getattr(args, "review_csv", None), budget_override=args.budget_override,
                         options=options)


def _run(args: argparse.Namespace, stages: tuple[str, ...] | None) -> int:
    cfg = build_config(args)
    if cfg.mode == "fixture":
        _log(f"FIXTURE run {cfg.run_id}: offline; model replies, live checks and the review are SIMULATED")
    results = P.run(cfg, stages=stages, force=tuple(args.force or ()), log=_log)
    _print_json({"run_id": cfg.run_id, "mode": cfg.mode, "results": results})
    return EXIT_OK


def cmd_fixture(args: argparse.Namespace) -> int:
    cfg = P.fixture_config(root=args.root, site_dir=args.out)
    _log("FIXTURE demonstration: offline; model replies, live re-verification and the lawyer's review are "
         f"SIMULATED from {P.FIXTURE_DIR.relative_to(P.ROOT)}/ and labelled as such (run fixture-*, "
         "model fixture-sim/*, reviewer SIMULADO)")
    if args.out:
        _log(f"FIXTURE export into {args.out} (as asked): watermarked, robots Disallow, never a live publication")
    rebuild = args.rebuild_site or bool(args.out)   # a done run re-exports into the newly asked directory
    results = P.run(cfg, force=("export",) if rebuild else (), log=_log)
    report = P.status(cfg)
    _print_json({"run_id": cfg.run_id, "mode": "fixture", "db_path": str(cfg.db_path),
                 "site": str(cfg.site_dir), "results": results, "funnel": report.get("funnel")})
    return EXIT_OK


def cmd_plan(args: argparse.Namespace) -> int:
    cfg = build_config(args)
    plan = P.plan(cfg)
    _print_json(plan)
    if cfg.mode == "live" and "launch" in plan and "refused" not in plan:
        _log("nothing was run. Once a human confirms, launch it with: " + plan["launch"])
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    _print_json(P.status(build_config(args)))
    return EXIT_OK


def cmd_ledger(args: argparse.Namespace) -> int:
    report = P.status(build_config(args))
    _print_json({"run_id": report["run_id"], "funnel": report.get("funnel"),
                 "invariant_problems": report.get("invariant_problems")})
    return EXIT_OK if not report.get("invariant_problems") else EXIT_REFUSED


def cmd_sign_review(args: argparse.Namespace) -> int:
    from . import ledger
    if P._has_fixture_part(args.csv) or args.signed_by.upper() == P.SIMULATED_REVIEWER:
        raise P.PipelineError("sign-review signs a real reviewer's CSV; fixture reviews are simulated by the pipeline")
    if not os.getenv(ledger.REVIEW_KEY_ENV):
        raise P.PipelineError(f"set {ledger.REVIEW_KEY_ENV} on the reviewer's machine to sign")
    manifest = ledger.sign_review_csv(args.csv, run_id=args.run_id, signed_by=args.signed_by)
    _print_json({"signed": str(args.csv), "manifest": str(ledger.manifest_path_for(args.csv)),
                 "csv_sha256": manifest["csv_sha256"], "signed_by": manifest["signed_by"]})
    return EXIT_OK


def reverify_command(cfg: P.RunConfig, *, live=None, lane: str | None = None, now=None) -> dict:
    """Live re-verification of a run's signed findings (``reverify.reverify_run``), logged to the run's G7 request
    log and checked against it afterwards. ``live`` injects a ``LiveSource`` (tests: offline transports)."""
    from . import config, reverify
    from .live_source import G7Violation, HttpLiveSource, check_request_log
    if cfg.mode != "live":
        raise P.PipelineError("reverify re-checks a real signed review against BOE/AEAT; a fixture review is simulated")
    if not Path(cfg.db_path).exists():
        raise P.PipelineError(f"no database at {cfg.db_path}: nothing was signed for run {cfg.run_id!r}")
    log_path = P.request_log_path(cfg)
    if live is None:
        live = HttpLiveSource(allowed_hosts=config.allowed_hosts("mvp"), log_path=log_path,
                              log_context={"run_id": cfg.run_id, "stage": "reverify"})
    conn = P.open_db(cfg)
    try:
        report = reverify.reverify_run(conn, cfg.run_id, live=live, lane=lane, now=now)
    except reverify.ReverifyError as exc:
        raise P.PipelineError(str(exc)) from exc
    finally:
        conn.close()
        try:
            check_request_log(log_path, run_id=cfg.run_id, hosts=config.allowed_hosts("mvp"))
        except G7Violation as exc:
            raise P.PipelineError(f"G7: {exc}") from exc
    return report.to_dict()


def cmd_reverify(args: argparse.Namespace) -> int:
    report = reverify_command(build_config(args), lane=args.lane)
    _print_json(report)
    if report["failed"]:
        _log(f"{report['failed']} finding(s) failed re-verification (evidence changed or unavailable): they are "
             "not publishable; rerun the pipeline and review them again")
        return EXIT_REFUSED
    return EXIT_OK


def cmd_fixtures_refresh(args: argparse.Namespace) -> int:
    from . import config
    files = P.build_live_fixture(args.corpus or config.FIXTURE_CORPUS_DIR, P.FIXTURE_DIR / "live")
    _print_json({"written": len(files), "dir": str(P.FIXTURE_DIR / "live")})
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m despatch.audit.es",
                                     description="Spain law review: offline fixture demonstration and gated live runs.")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fixture", help="run the whole offline demonstration (simulated models, checks and review)")
    p.add_argument("--root", type=Path, help="directory for the fixture database and site (default: _local/audit_es/fixture)")
    p.add_argument("--rebuild-site", action="store_true", help="re-export the site even if the run is already done")
    p.add_argument("--out", type=Path, help="export the watermarked fixture site here instead (only site/es-ley, i.e. "
                                            "its git-ignored data/, or a directory outside site/)")
    p.set_defaults(func=cmd_fixture)

    p = sub.add_parser("plan", help="print what a run would do and the launch command (offline; nothing is run)")
    _mode_args(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("run", help="run every stage in order (resumes; done stages are skipped)")
    _run_args(p)
    p.add_argument("--stages", nargs="+", choices=P.STAGES, help="only these stages (earlier ones must be done)")
    p.add_argument("--force", nargs="+", choices=P.FORCEABLE, help="re-run these idempotent stages even if done")
    p.set_defaults(func=lambda a: _run(a, tuple(a.stages) if a.stages else None))

    for stage in P.STAGES:
        if stage == "export":
            continue
        p = sub.add_parser(stage, help=f"run only the {stage!r} stage (earlier stages must be done)")
        _run_args(p)
        p.add_argument("--force", nargs="+", choices=[s for s in P.FORCEABLE if s == stage] or None,
                       help=argparse.SUPPRESS if stage not in P.FORCEABLE else "re-run even if done")
        p.set_defaults(func=lambda a, s=stage: _run(a, (s,)))

    p = sub.add_parser("status", help="stage table, funnel and open invariant problems of a run")
    _mode_args(p)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("ledger", help="the funnel ledger of a run (G1 check; exit 2 on problems)")
    _mode_args(p)
    p.set_defaults(func=cmd_ledger)

    from . import export
    p = sub.add_parser("export", help=export.HELP)
    export.add_arguments(p)
    p.set_defaults(func=export.run_from_args)

    p = sub.add_parser("sign-review", help="sign a filled review CSV on the reviewer's machine (DESPATCH_AUDIT_REVIEW_KEY)")
    p.add_argument("--csv", type=Path, required=True)
    p.add_argument("--run-id", required=True)
    p.add_argument("--signed-by", required=True, help="reviewer's initials")
    p.set_defaults(func=cmd_sign_review)

    p = sub.add_parser("reverify", help="re-check the evidence of signed findings live (no model call); attests "
                                        "only content-identical evidence, for an export after the 24 h window")
    _mode_args(p)
    p.add_argument("--lane", choices=("statute", "detector", "bill"), help="only this lane")
    p.set_defaults(func=cmd_reverify)

    p = sub.add_parser("fixtures-refresh", help="rebuild tests/audit_es/fixtures/pipeline/live/ from the synthetic corpus (dev)")
    p.add_argument("--corpus", type=Path, help="corpus directory (default: tests/audit_es/fixtures/corpus)")
    p.set_defaults(func=cmd_fixtures_refresh)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (P.StageIncomplete, P.AwaitingHumanReview) as exc:
        _log(f"waiting: {exc}")
        return EXIT_WAITING
    except P.StageFailed as exc:
        _log(f"failed (recorded; rerunning resumes): {exc}")
        return EXIT_FAILED
    except P.PipelineError as exc:
        _log(f"refused: {exc}")
        return EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
