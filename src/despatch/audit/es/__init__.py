"""Spain AI Law Review (Arco): the offline audit of Spanish law (docs/spain-ai-law-review-plan.md).

Stage 1 (corpus) modules: ``config`` (allowlist, Accept table, budget, paths), ``boe_client`` (S1–S11 client),
``store`` (SQLite schema §3.1), ``xmltext`` (<bloque>/<version> parsing), ``relations`` (S8 dictionary and
/analisis references), ``ingest`` (list, sweep, texts, sync, AEAT, fixture corpus) and ``sources.aeat``.

Nothing is imported here on purpose: importing the package must stay cheap and free of optional dependencies.
"""
