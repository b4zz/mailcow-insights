"""python3 tests/test_dmarc.py: reports come from anybody, and none of them may stop the import."""
import gzip
import io
import os
import sys
import time
import unittest
import zipfile
from email.message import EmailMessage

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "collector"))
import dmarc_reports as d  # noqa: E402

GOOD = b"""<?xml version="1.0"?><feedback><report_metadata><org_name>big.example</org_name><report_id>7</report_id><date_range><begin>1799900000</begin>
<end>1799986400</end></date_range></report_metadata><policy_published><domain>one.example</domain><p>none</p></policy_published><record><row>
<source_ip>192.0.2.1</source_ip><count>3</count><policy_evaluated><disposition>none</disposition><dkim>pass</dkim><spf>pass</spf></policy_evaluated></row>
<identifiers><header_from>one.example</header_from></identifiers></record></feedback>""".replace(b"1799900000", str(int(time.time()) - 86400).encode())


def packed(*files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            z.writestr(name, data)
    return out.getvalue()


def mail(*files):
    m = EmailMessage()
    m["Subject"] = "Report"
    m.set_content("see the attachment")
    for name, data in files:
        m.add_attachment(data, maintype="application", subtype="zip" if name.endswith("zip") else "gzip", filename=name)
    return m.as_bytes()


class Dmarc(unittest.TestCase):
    def read(self, *files):
        return d.reports_in(mail(*files), {"one.example"})

    def test_good(self):
        for f in (("r.xml.gz", gzip.compress(GOOD)), ("r.zip", packed(("r.xml", GOOD)))):
            found, bad = self.read(f)
            self.assertEqual((len(found), bad), (1, []))
            self.assertEqual(found[0][1][0]["source_ip"], "192.0.2.1")

    def test_bad_ones_are_skipped_and_the_next_is_read(self):
        whole = gzip.compress(GOOD)
        lies = bytearray(packed(("r.xml", GOOD)))
        lies[-60:-50] = b"\xff" * 10
        bad = {"empty.zip": packed(), "cut.gz": whole[:60], "damaged.gz": whole[:30] + b"\xff" * 40 + whole[70:], "text.gz": b"hello", "text.zip": b"PK\x03\x04", "lies.zip": bytes(lies),
               "half.gz": gzip.compress(GOOD[:200]), "count.gz": gzip.compress(GOOD.replace(b"<count>3<", b"<count>many<")),
               "date.gz": gzip.compress(GOOD.replace(b"<begin>", b"<begin>" + b"9" * 400)), "nothing.gz": gzip.compress(b""), "deep.gz": gzip.compress(b"<a>" * 200000)}
        for name, data in bad.items():
            with self.subTest(name):
                found, _ = self.read((name, data), ("good.xml.gz", whole))
                self.assertIn("192.0.2.1", str(found))

    def test_dtd(self):
        evil = GOOD.replace(b"?>", b'?><!DOCTYPE x [<!ENTITY a "b">]>', 1)
        for xml in (evil, evil.decode().encode("utf-16"), evil.decode().encode("utf-16-be")):
            self.assertEqual(self.read(("r.xml.gz", gzip.compress(xml)))[0], [])

    def test_bomb(self):
        for f in (("r.xml.gz", gzip.compress(b" " * (d.MAX_XML_BYTES + 9))), ("r.zip", packed(("r.xml", b" " * (d.MAX_XML_BYTES + 9))))):
            self.assertEqual(self.read(f)[0], [])

    def test_other_domains(self):
        self.assertEqual(self.read(("r.xml.gz", gzip.compress(GOOD.replace(b"one.example", b"two.example"))))[0], [])

    def test_not_even_an_email(self):
        for raw in (b"", b"\0" * 50, b"Content-Type: multipart/mixed; boundary=\"\"\n\n--\n"):
            d.reports_in(raw, {"one.example"})


if __name__ == "__main__":
    unittest.main()
