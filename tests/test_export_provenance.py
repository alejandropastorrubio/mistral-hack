"""Offline tests: every analytical export carries the Arco origin / AI-assistance declaration in the file itself.

Each test goes through a normal entry point (the HTTP export routes, the dossier import route, the outreach CLI),
then reads the bytes it produced with standard parsers: zipfile + ElementTree for DOCX, html.parser for HTML,
json for the dossier and the delimited text record.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from contextlib import redirect_stdout
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

from test_desk_api import _check, _claim, _Desk, _turn
from test_trojan_brief import SID as CLI_SID
from test_trojan_brief import _Workspace, tb

from despatch.live import provenance

NS = {
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
    "op": "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties",
    "vt": "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes",
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
}
RECORD_KEYS = {"schema", "origin", "generator", "artifact", "ai_assisted", "scope",
               "human_review"}
VISIBLE_NOTE = ("AI-assisted briefing. Check quotations against the transcript and figures against cited sources "
                "before sharing.")
RECIPIENT = "Acme Public Affairs"


# ------------------------------------------------------------------------------------------------ readers
def read_docx(data: bytes) -> tuple[dict, dict]:
    """(provenance record, core properties) from a .docx, checking the package registers both property parts."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        names = set(zf.namelist())
        parts = {n: ET.fromstring(zf.read(n)) for n in names if n.endswith((".xml", ".rels"))}  # all well-formed
    overrides = {o.get("PartName"): o.get("ContentType")
                 for o in parts["[Content_Types].xml"].findall("ct:Override", NS)}
    for part_name in overrides:
        assert part_name.lstrip("/") in names, f"{part_name} registered but missing"
    assert overrides["/docProps/core.xml"] == "application/vnd.openxmlformats-package.core-properties+xml"
    assert overrides["/docProps/custom.xml"] == \
        "application/vnd.openxmlformats-officedocument.custom-properties+xml"
    rels = {r.get("Type"): r.get("Target") for r in parts["_rels/.rels"].findall("rel:Relationship", NS)}
    ids = [r.get("Id") for r in parts["_rels/.rels"].findall("rel:Relationship", NS)]
    assert len(ids) == len(set(ids))
    assert rels["http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"] == \
        "word/document.xml"
    assert rels["http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"] == \
        "docProps/core.xml"
    assert rels["http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties"] == \
        "docProps/custom.xml"

    props = parts["docProps/custom.xml"].findall("op:property", NS)
    assert [p.get("name") for p in props] == ["arco-provenance"]
    assert props[0].get("fmtid") == "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" and props[0].get("pid") == "2"
    value = props[0].findtext("vt:lpwstr", namespaces=NS)
    assert value and len(value) <= 255
    record = json.loads(value)

    core = parts["docProps/core.xml"]
    core_props = {
        "creator": core.findtext("dc:creator", namespaces=NS),
        "keywords": core.findtext("cp:keywords", namespaces=NS),
        "description": core.findtext("dc:description", namespaces=NS),
        "elements": [el.tag for el in core],
        "text": "".join(core.itertext()) + "".join(parts["docProps/custom.xml"].itertext()),
    }
    return record, core_props


def docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        doc = ET.fromstring(zf.read("word/document.xml"))
    return "\n".join("".join(t.text or "" for t in p.iter(f"{{{NS['w']}}}t")) for p in doc.iter(f"{{{NS['w']}}}p"))


class _Meta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_head = False
        self.meta: list[tuple[dict, bool]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.in_head = True
        elif tag == "meta":
            self.meta.append((dict(attrs), self.in_head))

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False

    def handle_data(self, data):
        self.text.append(data)


def read_html(text: str) -> tuple[dict, str, str]:
    """(provenance record, generator meta, visible text) from an HTML export."""
    parser = _Meta()
    parser.feed(text)
    parser.close()
    found = [(attrs, in_head) for attrs, in_head in parser.meta if attrs.get("name") == "arco-provenance"]
    assert len(found) == 1, found
    assert found[0][1], "the provenance meta must sit in <head>"
    generator = [a.get("content") for a, _ in parser.meta if a.get("name") == "generator"]
    assert len(generator) == 1
    return json.loads(found[0][0]["content"]), generator[0], " ".join(parser.text)


def read_text_record(text: str) -> tuple[dict, list[str]]:
    """(provenance record, the lines before it): exactly one record line, and it is the last line."""
    lines = text.rstrip("\n").split("\n")
    records = [i for i, line in enumerate(lines) if line.startswith("Arco-Provenance: ")]
    assert records == [len(lines) - 1], records
    return json.loads(lines[-1][len("Arco-Provenance: "):]), lines[:-1]


def record_line_is_ascii(text: str) -> bool:
    """The record line survives any mail transport: plain ASCII, one line."""
    return text.rstrip("\n").split("\n")[-1].isascii()


def read_markdown_record(text: str) -> tuple[dict, list[str]]:
    lines = text.rstrip("\n").split("\n")
    assert sum("Arco-Provenance:" in line for line in lines) == 1
    match = re.fullmatch(r"<!-- Arco-Provenance: (\{.*\}) -->", lines[-1])
    assert match, lines[-1]
    return json.loads(match.group(1)), lines[:-1]


# ------------------------------------------------------------------------------------------------ checks
class _RecordChecks:
    def assert_record(self, record: dict, artifact: str):
        self.assertEqual(set(record), RECORD_KEYS)
        self.assertEqual(record["schema"], "arco.provenance.v1")
        self.assertEqual(record["origin"], "arco")
        self.assertEqual(record["generator"], "Arco Intelligence")
        self.assertEqual(record["artifact"], artifact)
        self.assertIs(record["ai_assisted"], True)
        self.assertEqual(record["scope"], "export_workflow")
        self.assertEqual(record["human_review"], "not_recorded")        # never claims a review happened
        self.assertEqual(record, provenance.record(artifact))
        flat = json.dumps(record).lower()
        for overclaim in ("synthetic", "verified", "reviewed by", "approved", "fact-checked by"):
            self.assertNotIn(overclaim, flat)
        self.assert_no_leaks(json.dumps(record))

    def assert_no_leaks(self, metadata: str):
        """No recipient, sitting, path, URL, host or timestamp in the metadata."""
        for leak in (RECIPIENT, "acme", "Client Board", "/Users", "/tmp", "_local", "http", "@", "2026", "T12:"):
            self.assertNotIn(leak.lower(), metadata.lower())


class ServerExportProvenanceTests(_RecordChecks, _Desk):
    SID = "2026-12-01-provenance"

    def setUp(self):
        super().setUp()
        self.add_session(self.SID, title="Grid funding sitting")
        self.hub.publish([
            _turn(self.SID, "t_0001", 0, 30, text="The grid fund is twelve billion pounds."),
            _claim(self.SID, "c_1", "t_0001", "The grid fund is twelve billion pounds"),
            _check(self.SID, "c_1", "supported", conclusion="Treasury paper confirms it.",
                   sources=[{"url": "https://www.gov.uk/budget-2026", "label": "HM Treasury"}]),
            {"type": "briefing", "session": self.SID, "id": "briefing", "headline": "Fund confirmed",
             "summary": "Ministers defended the fund.",
             "quotes": [{"speaker": "Ada Lovelace", "quote": "The grid fund is twelve billion pounds."}]},
        ])

    def export(self, fmt, **params):
        res = self.client.get(f"/live/sessions/{self.SID}/export", params={"format": fmt, **params})
        self.assertEqual(res.status_code, 200, res.text)
        return res

    def test_text_keeps_quoted_records_in_the_body(self):
        quoted = 'Arco-Provenance: {"origin":"quoted example"}'
        self.hub.publish([{"type": "briefing", "session": self.SID, "id": "briefing",
                           "headline": quoted, "summary": quoted}])
        record, body = read_text_record(self.export("email").text)
        self.assert_record(record, "executive_briefing")
        self.assertIn("> " + quoted, body)

    def test_workflow_scope_for_empty_and_transcript_only_exports(self):
        empty_sid = "empty-provenance"
        self.add_session(empty_sid, title="Empty sitting")
        empty = self.client.get(f"/live/sessions/{empty_sid}/export", params={"format": "email"})
        self.assertEqual(empty.status_code, 200)
        self.assert_record(read_text_record(empty.text)[0], "executive_briefing")

        dossier = self.export("json").json()
        dossier.pop("provenance")
        dossier["events"] = [event for event in dossier["events"] if event["type"] == "turn"]
        dossier["state"] = {"turns": dossier["state"]["turns"]}
        imported = self.client.post("/live/sessions/import-dossier", json=dossier)
        self.assertEqual(imported.status_code, 200, imported.text)
        url = f"/live/sessions/{imported.json()['session']}/export"
        result = self.client.get(url, params={"format": "json"}).json()
        self.assertEqual(len(result["state"]["turns"]), 1)
        self.assertFalse(result["state"]["claims"])
        self.assert_record(result["provenance"], "analytical_dossier")

    def test_docx_brief_registers_native_document_properties(self):
        res = self.export("docx", prepared_for=RECIPIENT)
        record, core = read_docx(res.content)
        self.assert_record(record, "executive_briefing")
        self.assertEqual(core["creator"], "Arco Intelligence")
        self.assertEqual(core["keywords"], "Arco; AI-assisted")
        self.assertEqual(core["description"], provenance.DECLARATION)
        self.assertFalse(any("created" in tag or "modified" in tag for tag in core["elements"]))  # no run dates
        self.assert_no_leaks(core["text"])
        text = docx_text(res.content)
        self.assertIn(VISIBLE_NOTE, text)                       # the visible editorial note is unchanged
        self.assertIn("Fund confirmed", text)
        self.assertIn("ACME PUBLIC AFFAIRS", text)              # the recipient stays in the visible body only
        # The same bytes from the briefing route, and on every run (fixed zip timestamps, no per-run values).
        again = self.client.get("/live/briefing/export", params={"session": self.SID, "format": "docx",
                                                                 "prepared_for": RECIPIENT})
        self.assertEqual(again.content, res.content)

    def test_docx_metadata_is_identical_for_every_recipient_and_sitting(self):
        _, first = read_docx(self.export("docx", prepared_for=RECIPIENT).content)
        other_sid = "2026-12-02-other"
        self.add_session(other_sid, title="Another sitting")
        self.hub.publish([_turn(other_sid, "t_9", 0, 5, text="Another line.")])
        res = self.client.get(f"/live/sessions/{other_sid}/export",
                              params={"format": "docx", "prepared_for": "Client Board", "prepared_by": "Custom Org"})
        record, second = read_docx(res.content)
        self.assertEqual(first["text"], second["text"])
        self.assertEqual(record["generator"], "Arco Intelligence")  # canonical, not the free-text prepared_by

    def test_print_html_brief_has_head_metadata(self):
        res = self.export("briefing_html", prepared_for=RECIPIENT)
        record, generator, visible = read_html(res.text)
        self.assert_record(record, "executive_briefing")
        self.assertEqual(generator, "Arco Intelligence")
        self.assertIn(VISIBLE_NOTE, visible)
        self.assertIn("Prepared for: " + RECIPIENT, visible)
        self.assertIn("@media print", res.text)

    def test_email_brief_ends_with_one_record_line(self):
        for route in (f"/live/sessions/{self.SID}/export?format=email&prepared_for=Acme+Public+Affairs",
                      f"/live/briefing/export?session={self.SID}&format=txt&prepared_for=Acme+Public+Affairs"):
            with self.subTest(route=route):
                res = self.client.get(route)
                self.assertEqual(res.status_code, 200, res.text)
                record, body = read_text_record(res.text)
                self.assert_record(record, "executive_briefing")
                self.assertEqual(body[-1], f"Prepared by Arco Intelligence. {VISIBLE_NOTE}")
                self.assertEqual(body[0], "EXECUTIVE BRIEFING: Grid funding sitting")
                self.assertEqual(body[-2], "---")
                self.assertTrue(record_line_is_ascii(res.text))

    def test_dossier_json_md_and_html_carry_the_record(self):
        dossier = self.export("json").json()
        self.assertEqual(dossier["schema"], "despatch.dossier.v1")
        self.assert_record(dossier["provenance"], "analytical_dossier")

        md = self.export("md").text
        record, body = read_markdown_record(md)
        self.assert_record(record, "analytical_dossier")
        self.assertTrue(md.startswith("# Grid funding sitting\n"))
        self.assertIn("The grid fund is twelve billion pounds.", "\n".join(body))

        html_out = self.export("html").text
        record, generator, visible = read_html(html_out)
        self.assert_record(record, "analytical_dossier")
        self.assertEqual(generator, "Arco Intelligence")
        self.assertIn("Grid funding sitting", visible)

    def test_dossier_import_accepts_new_and_legacy_v1_dossiers(self):
        dossier = self.export("json").json()
        legacy = {k: v for k, v in dossier.items() if k != "provenance"}
        for payload in (dossier, legacy):
            with self.subTest(has_provenance="provenance" in payload):
                res = self.client.post("/live/sessions/import-dossier", json=payload)
                self.assertEqual(res.status_code, 200, res.text)
                body = res.json()
                self.assertEqual(body["events"], 4)
                again = self.client.get(f"/live/sessions/{body['session']}/export", params={"format": "json"}).json()
                self.assertEqual(again["provenance"], provenance.record("analytical_dossier"))
                self.assertEqual([t["text"] for t in again["state"]["turns"]],
                                 ["The grid fund is twelve billion pounds."])


class OutreachCliProvenanceTests(_RecordChecks, _Workspace):
    def test_cli_pack_files_carry_the_same_record_as_the_routes(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(tb.main([str(self.dossier(lang="en")), "--prepared-for", RECIPIENT,
                                      "--out-root", str(self.out)]), 0)
        manifest = json.loads((self.out / f"{CLI_SID}-acme-public-affairs" / "manifest.json").read_text("utf-8"))
        files = self.pack_files(manifest, "acme-public-affairs")

        docx_bytes = files["docx"].read_bytes()
        record, core = read_docx(docx_bytes)
        self.assert_record(record, "executive_briefing")
        self.assert_no_leaks(core["text"])
        self.assertIn(VISIBLE_NOTE, docx_text(docx_bytes))

        record, _, visible = read_html(files["html"].read_text(encoding="utf-8"))
        self.assert_record(record, "executive_briefing")
        self.assertIn(VISIBLE_NOTE, visible)

        record, body = read_text_record(files["txt"].read_text(encoding="utf-8"))
        self.assert_record(record, "executive_briefing")
        self.assertEqual(body[-1], f"Prepared by Arco Intelligence. {VISIBLE_NOTE}")

        # Re-running the CLI renders byte-identical briefs, so the manifest digests are stable.
        with redirect_stdout(io.StringIO()):
            self.assertEqual(tb.main([str(self.dossier(lang="en")), "--prepared-for", RECIPIENT,
                                      "--out-root", str(self.out), "--force"]), 0)
        self.assertEqual(Path(files["docx"]).read_bytes(), docx_bytes)
