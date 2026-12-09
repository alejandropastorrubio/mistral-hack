"""xmlsafe: Expat never sees a DTD, an entity declaration or a re-encoded document hiding one."""

import asyncio
import threading
import unittest
from unittest.mock import patch

from despatch.factcheck.statute import xmlsafe
from despatch.factcheck.statute.xmlsafe import UnsafeXML, check_bytes, parse, parse_async
from despatch.factcheck.statute_fixtures import FIXTURES

DOCTYPE = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><a>&lol;</a>'


class XmlSafeTests(unittest.TestCase):
    def reason(self, raw, max_bytes=None):
        with self.assertRaises(UnsafeXML) as caught:
            parse(raw, max_bytes)
        return str(caught.exception)

    def test_doctype_and_entity_rejected(self):
        self.assertEqual(self.reason(DOCTYPE), "dtd")
        self.assertEqual(self.reason(b"<a><!ENTITY x SYSTEM 'file:///etc/passwd'></a>"), "dtd")
        self.assertEqual(self.reason(b"<a/>\n<!doctype a>"), "dtd")

    def test_utf16_and_utf32_boms_rejected(self):
        for encoding, bom in (("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff"),
                              ("utf-32-le", b"\xff\xfe\x00\x00"), ("utf-32-be", b"\x00\x00\xfe\xff")):
            with self.subTest(encoding=encoding):
                self.assertEqual(self.reason(bom + "<a/>".encode(encoding)), "bom")

    def test_doctype_hidden_by_utf16_is_still_rejected(self):
        hidden = DOCTYPE.decode().replace('<?xml version="1.0"?>', '<?xml version="1.0" encoding="UTF-16"?>')
        self.assertEqual(self.reason(hidden.encode("utf-16-le")), "nul_bytes")
        self.assertEqual(self.reason(b"\xff\xfe" + hidden.encode("utf-16-le")), "bom")

    def test_non_utf8_declaration_rejected(self):
        for encoding in ("ISO-8859-1", "windows-1252", "UTF-16", "utf-7"):
            with self.subTest(encoding=encoding):
                self.assertEqual(self.reason(f'<?xml version="1.0" encoding="{encoding}"?><a/>'.encode()), "encoding")
        self.assertEqual(parse(b'<?xml version="1.0" encoding="UTF-8"?><a/>').tag, "a")
        self.assertEqual(parse(b"<?xml version='1.0' encoding='us-ascii'?><a/>").tag, "a")

    def test_invalid_utf8_rejected(self):
        self.assertEqual(self.reason(b"<a>\xc3\x28</a>"), "invalid_utf8")

    def test_utf8_bom_rejected_and_plain_utf8_allowed(self):
        self.assertEqual(self.reason(b"\xef\xbb\xbf<a>caf\xc3\xa9</a>"), "bom")
        self.assertEqual(parse(b"<a>caf\xc3\xa9</a>").text, "café")

    def test_nul_bytes_anywhere_rejected(self):
        self.assertEqual(self.reason(b"<a>" + b"x" * 100 + b"\x00</a>"), "nul_bytes")

    def test_non_utf8_transport_charset_rejected(self):
        for content_type in ("application/xml; charset=ISO-8859-1", "text/xml;charset='windows-1252'",
                             "application/xml; charset=utf-16"):
            with self.subTest(content_type=content_type):
                with self.assertRaises(UnsafeXML) as caught:
                    parse(b"<a>plain ascii</a>", None, content_type)
                self.assertEqual(str(caught.exception), "encoding")
        for content_type in ("application/xml; charset=utf-8", "application/xml;charset=UTF-8", "application/xml", None):
            with self.subTest(content_type=content_type):
                self.assertEqual(parse(b"<a/>", None, content_type).tag, "a")

    def test_byte_cap(self):
        self.assertEqual(self.reason(b"<a>" + b"x" * 100 + b"</a>", max_bytes=50), "too_large")
        self.assertEqual(check_bytes(b"<a/>", max_bytes=4), "<a/>")

    def test_malformed_xml_is_unsafe_not_a_crash(self):
        self.assertEqual(self.reason(b"<a><b></a>"), "parse_error")

    def test_parse_async_runs_in_a_thread(self):
        seen = []
        original = xmlsafe.parse

        def recording(raw, max_bytes=None, content_type=None):
            seen.append(threading.get_ident())
            return original(raw, max_bytes, content_type)

        with patch.object(xmlsafe, "parse", recording):
            root = asyncio.run(parse_async(b"<a/>"))
        self.assertEqual(root.tag, "a")
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], threading.get_ident())

    def test_every_xml_fixture_parses(self):
        for path in sorted(FIXTURES.glob("*.xml")):
            with self.subTest(file=path.name):
                self.assertIsNotNone(parse(path.read_bytes(), 512 * 1024))


if __name__ == "__main__":
    unittest.main()
