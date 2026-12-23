"""python3 tests/test_files.py: root's scripts are not led astray by links in the folders of the app."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "collector"))
import mailbox_actions as ma  # noqa: E402
import mailbox_scan as ms  # noqa: E402
import quarantine_actions as qa  # noqa: E402
import safe_files as sf  # noqa: E402

ID = "a" * 32
OWNERS = []


class Files(unittest.TestCase):
    def setUp(self):
        self.base = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base)
        app = f"{self.base}/data/insights"
        for d in ("mactions", "mresults", "mjobs", "qactions", "qresults"):
            os.makedirs(f"{app}/{d}")
        self.app, self.secret = app, f"{self.base}/secret"
        self.put(self.secret, "root only")
        for obj, name, value in ((sf, "BASE", self.base), (ms, "JOBS", f"{self.base}/data/mailbox-jobs"), (ms, "SHOWN", f"{app}/mjobs"), (ma, "QDIR", f"{app}/mactions"), (ma, "RDIR", f"{app}/mresults"),
                                 (qa, "QDIR", f"{app}/qactions"), (qa, "RDIR", f"{app}/qresults")):
            self.addCleanup(setattr, obj, name, getattr(obj, name))
            setattr(obj, name, value)
        # Giving a file to somebody else needs root; here it is only noted.
        self.addCleanup(setattr, sf.os, "fchown", os.fchown)
        OWNERS.clear()
        sf.os.fchown = lambda fd, uid, gid: OWNERS.append((os.fstat(fd).st_ino, uid))

    def put(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def untouched(self):
        with open(self.secret) as f:
            self.assertEqual(f.read(), "root only")
        self.assertNotIn(os.stat(self.secret).st_ino, [i for i, _ in OWNERS])

    def test_write_replaces_a_link(self):
        for name in ("x.json", "x.json.tmp"):
            os.symlink(self.secret, f"{self.app}/{name}")
        sf.write_json(f"{self.app}/x.json", {"a": 1}, 101, 101)
        self.untouched()
        self.assertFalse(os.path.islink(f"{self.app}/x.json"))
        self.assertEqual(sf.read_json(f"{self.app}/x.json"), {"a": 1})
        self.assertEqual(os.stat(f"{self.app}/x.json").st_mode & 0o777, 0o600)

    def test_folder_that_is_a_link(self):
        os.makedirs(f"{self.base}/etc")
        os.rmdir(f"{self.app}/mjobs")
        os.symlink(f"{self.base}/etc", f"{self.app}/mjobs")
        for go in (lambda: sf.write_json(f"{self.app}/mjobs/x", 1), lambda: sf.folder(f"{self.app}/mjobs", 101, 101, 0o700), lambda: sf.names(f"{self.app}/mjobs"),
                   lambda: sf.folder(f"{self.app}/mjobs/deeper", 101, 101, 0o700)):
            self.assertRaises(OSError, go)
        self.assertEqual(os.listdir(f"{self.base}/etc"), [])
        self.assertRaises(ValueError, sf.write_json, f"{self.base}/../x", 1)

    def test_read(self):
        p = f"{self.app}/r"
        os.symlink(self.secret, p)
        self.assertRaises(OSError, sf.read_json, p)
        os.remove(p)
        os.mkfifo(p)
        self.assertRaises((OSError, ValueError), sf.read_json, p)       # and does not wait for a writer
        os.remove(p)
        self.put(p, "[" * 200000)
        self.assertRaises(ValueError, sf.read_json, p)
        self.put(p, json.dumps("x" * 100))
        self.assertRaises(ValueError, sf.read_json, p, 50)
        self.assertEqual(sf.names(f"{self.app}/nowhere"), [])

    def test_failed_write_leaves_nothing(self):
        self.assertRaises(TypeError, sf.write_json, f"{self.app}/x.json", object())
        self.assertFalse([n for n in os.listdir(self.app) if n.startswith("x.json")])

    def test_planted_requests_and_answers(self):
        for mod, q, r in ((qa, "qactions", "qresults"), (ma, "mactions", "mresults")):
            with self.subTest(q):
                os.symlink(self.secret, f"{self.app}/{q}/{ID}.req")
                for name in (f"{ID}.res", f"{ID}.res.tmp"):
                    os.symlink(self.secret, f"{self.app}/{r}/{name}")
                thread = mod.handle(f"{ID}.req")
                if thread:
                    thread.join(20)
                self.untouched()
                self.assertFalse(os.path.lexists(f"{self.app}/{q}/{ID}.req"))
                self.assertFalse(os.path.islink(f"{self.app}/{r}/{ID}.res"))
                self.assertIn("error", sf.read_json(f"{self.app}/{r}/{ID}.res"))

    def test_strange_things_do_not_stop_the_workers(self):
        for mod, q in ((qa, "qactions"), (ma, "mactions")):
            with self.subTest(q):
                self.addCleanup(setattr, mod, "LINGER", mod.LINGER)
                mod.LINGER = 1
                os.makedirs(f"{self.app}/{q}/folder/inside")
                os.mkdir(f"{self.app}/{q}/{ID}.req")
                os.symlink("/nowhere", f"{self.app}/{q}/dangling")
                self.put(f"{self.app}/{q}/note", "x")
                began = time.time()
                mod.main()
                self.assertLess(time.time() - began, 20)
                self.assertEqual({"folder", f"{ID}.req"}, set(os.listdir(f"{self.app}/{q}")))
        self.untouched()

    def test_queue_is_taken_over_once(self):
        name = "b" * 32 + ".json"
        done = {"id": "1", "status": "done", "at": time.time(), "req": {}, "sig": "s"}
        self.put(f"{self.app}/mjobs/{name}", json.dumps([done, {**done, "id": "2", "status": "waiting", "req": {"user": "root", "op": "x"}}]))
        self.put(f"{self.app}/mjobs/{'c' * 32}.json", "{broken")
        ma.take_over()
        self.assertEqual([j["id"] for j in sf.read_json(f"{ms.JOBS}/{name}")], ["1"])
        self.put(f"{self.app}/mjobs/{name}", json.dumps([{**done, "id": "evil"}]))       # the app's copy counts for nothing now
        ma.take_over()
        self.assertEqual([j["id"] for j in sf.read_json(f"{ms.JOBS}/{name}")], ["1"])
        self.assertEqual(os.stat(ms.JOBS).st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
