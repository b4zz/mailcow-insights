"""python3 tests/test_override.py: only Insights' own lines in docker-compose.override.yml change."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mailcow", "override.py")
BASE = "/opt/mailcow-insights"
AUTH, RUN = f"      - {BASE}/mailcow/auth.php:/insights/auth.php:ro", f"      - {BASE}/run:/run/insights"
OTHER = "  dovecot-mailcow:\n    logging:\n      driver: \"json-file\"\n"
BLOCK = f"  # BEGIN insights (x)\n  php-fpm-mailcow:\n    volumes:\n{AUTH}\n\n  nginx-mailcow:\n    volumes:\n{RUN}\n  # END insights\n"
FULL = BLOCK.replace("volumes:\n" + AUTH, "volumes:\n      - /opt/a/app:/a/app:ro # a\n      - /opt/b/auth.php:/b/auth.php:ro # b\n" + AUTH) \
            .replace("volumes:\n" + RUN, "volumes:\n      - /opt/b/run:/run/b:ro # b\n" + RUN)


class Override(unittest.TestCase):
    def run_tool(self, text, *args):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "o.yml")
            if text is not None:
                pathlib.Path(p).write_text(text)
            rc = subprocess.run([sys.executable, "-I", TOOL, args[0], p, *args[1:]]).returncode
            return rc, pathlib.Path(p).read_text() if os.path.exists(p) else None

    def test_in_place_is_left_alone(self):
        for text in ("services:\n" + OTHER + "\n" + BLOCK, "services:\n" + OTHER + "\n" + FULL):
            self.assertEqual(self.run_tool(text, "add", BASE), (0, text))

    def test_add_keeps_everything_else(self):
        missing = "\n".join(l for l in ("services:\n" + OTHER + FULL).splitlines() if l not in (AUTH, RUN)) + "\n"
        for text in (None, "services:\n", "services:\n" + OTHER, missing):
            rc, new = self.run_tool(text, "add", BASE)
            self.assertEqual(rc, 3)
            self.assertIn(AUTH.strip(), new)
            self.assertIn(RUN.strip(), new)
            left = [l for l in new.splitlines() if not l.endswith("# insights")]
            self.assertEqual(left, (text or "").splitlines())
            self.assertEqual(self.run_tool(new, "add", BASE), (0, new))

    def test_wrong_place_is_corrected(self):
        rc, new = self.run_tool("services:\n" + BLOCK.replace(BASE, "/srv/old"), "add", BASE)
        self.assertEqual(rc, 3)
        self.assertNotIn("/srv/old", new)
        self.assertEqual(new.count("/insights/auth.php"), 1)

    def test_remove(self):
        rc, new = self.run_tool("services:\n" + OTHER + FULL, "remove")
        self.assertEqual(rc, 3)
        self.assertEqual([l for l in ("services:\n" + OTHER + FULL).splitlines() if l not in (AUTH, RUN)], new.splitlines())
        rc, new = self.run_tool("services:\n" + OTHER + BLOCK, "remove")
        self.assertEqual((rc, "".join(new.split())), (3, "".join(("services:\n" + OTHER).split())))
        self.assertEqual(self.run_tool("services:\n" + BLOCK, "remove"), (3, None))
        self.assertEqual(self.run_tool("services:\n" + OTHER, "remove"), (0, "services:\n" + OTHER))

    def test_last_one_out(self):
        """The headings may be another add-on's that left before us. Docker refuses headings with nothing under them."""
        new = self.run_tool(None, "add", BASE)[1]
        self.assertEqual(self.run_tool(new.replace(": # insights", ": # other"), "remove"), (3, None))
        self.assertEqual(self.run_tool("networks:\n  a: {}\n" + new.replace(": # insights", ": # other"), "remove"), (3, "networks:\n  a: {}\n"))


if __name__ == "__main__":
    unittest.main()
