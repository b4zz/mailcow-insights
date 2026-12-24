"""python3 tests/test_access.py: who sees what, and what a request must bring along."""
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import http.client
import socket

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "app"))
TMP = tempfile.mkdtemp(dir="/tmp")
KEY, STORE_KEY = "k" * 40, "s" * 40
for name, text in (("key", KEY), ("store", STORE_KEY)):
    with open(f"{TMP}/{name}", "w") as f:
        f.write(text)
os.environ.update(INSIGHTS_KEY_FILE=f"{TMP}/key", INSIGHTS_STORE_KEY_FILE=f"{TMP}/store", INSIGHTS_DB=f"{TMP}/insights.db", INSIGHTS_DATA=TMP, INSIGHTS_SOCKET=f"{TMP}/s")
import server as S  # noqa: E402

N = S.notify


def tearDownModule():
    shutil.rmtree(TMP)


def head(user, role, domains=""):
    return {"X-Insights-User": user, "X-Insights-Role": role, "X-Insights-Domains": domains}


ANNA, BOSS, ROOT = head("anna@one.example", "user"), head("boss", "domainadmin", "one.example,two.example"), head("root", "admin")


class Busy(unittest.TestCase):
    def test_many_at_once(self):
        """The browser asks for all files of a page in the same moment; nobody may be turned away. Only Linux shows it."""
        s = S.Server(f"{TMP}/busy", None)       # not taking anyone in yet
        self.addCleanup(s.server_close)
        for _ in range(60):
            c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(c.close)
            c.setblocking(False)
            c.connect(f"{TMP}/busy")


class Domains(unittest.TestCase):
    def test_names(self):
        for d in ("a.io", "one.example", "xn--dk-lka.example", "a-b.c-d.example", "a" * 63 + ".example"):
            self.assertTrue(S.is_domain(d), d)
        for d in ("", "a.b", "example", ".example", "one..example", "one.example.", "-a.example", "a-.example", "a.ex4mple", "a_b.example", "a.example\n",
                  "é.example", "One.example", "a" * 64 + ".example", "a." * 126 + "com"):
            self.assertFalse(S.is_domain(d), d)


class Scopes(unittest.TestCase):
    def test_who(self):
        for h in ({}, head("", "admin"), head("x", ""), head("x", "root"), head("not an address", "user"), head("boss", "domainadmin"), head("boss", "domainadmin", "bad domain, \"")):
            with self.subTest(h):
                self.assertRaises(S.Forbidden, S.Scope, h)

    def test_domains(self):
        self.assertEqual(S.Scope(BOSS).domains, ["one.example", "two.example"])
        self.assertEqual(S.Scope(BOSS, "two.example").domains, ["two.example"])
        for d in ("three.example", "one.example.evil.example", "one.example|x", ".*"):
            self.assertRaises(S.Forbidden, S.Scope, BOSS, d)
        self.assertRaises(S.Forbidden, S.Scope, ROOT, '" or 1=1')
        self.assertIsNone(S.Scope(ROOT).domains)
        self.assertFalse(S.Scope(ROOT, "one.example").everything)

    def test_a_user_cannot_choose_a_domain(self):
        self.assertIsNone(S.Scope(ANNA, "two.example").domain)
        self.assertEqual(S.Scope(ANNA).selectable_domains(), [])

    def test_filters_are_exact(self):
        def matches(scope, address):
            return bool(re.search(scope._addr_regex(), address))
        self.assertTrue(matches(S.Scope(ANNA), "Anna@One.example"))
        for other in ("bo@one.example", "xanna@one.example", "anna@one.example.evil", "anna@oneXexample"):
            self.assertFalse(matches(S.Scope(ANNA), other), other)
        self.assertTrue(matches(S.Scope(BOSS), "bo@two.example"))
        for other in ("a@three.example", "a@sub.one.example", "a@one.example.evil", "a@oneXexample"):
            self.assertFalse(matches(S.Scope(BOSS), other), other)

    def test_every_role_has_only_its_menu(self):
        for role in ("user", "domainadmin"):
            for page in ("server/status", "server/services", "server/load", "types", "emails/everyone", "flow/delivery"):
                self.assertFalse(S.may_see(role, page), page)
        self.assertEqual(set(S.MENU), {"user", "domainadmin", "admin"})


class Links(unittest.TestCase):
    def setUp(self):
        if S.STORE is None:
            S.STORE = N.Store(os.environ["INSIGHTS_DB"]) if hasattr(N, "Store") else None
        self.addCleanup(setattr, N, "identity", N.identity)
        self.who = {"anna@one.example": ("user", ["one.example"]), "boss": ("domainadmin", ["one.example"]), "root": ("admin", None)}
        N.identity = lambda login: self.who.get(login)

    def token(self, login, now=None):
        return N.link_token(login, now, S.STORE)

    def test_only_mailboxes(self):
        scope = S.link_scope(self.token("anna@one.example"))
        self.assertEqual((scope.role, scope.user), ("user", "anna@one.example"))
        for login in ("boss", "root", "gone@one.example"):
            self.assertIsNone(S.link_scope(self.token(login)))

    def test_changed_or_old(self):
        good = self.token("anna@one.example")
        body, exp, sig = good.split(".")
        other = self.token("root").split(".")[0]
        for bad in (f"{other}.{exp}.{sig}", f"{body}.{int(exp, 16) + 9:x}.{sig}", f"{body}.{exp}.", "", "..", good + "x", self.token("anna@one.example", time.time() - 40 * 86400)):
            self.assertIsNone(S.link_scope(bad))
        self.who.clear()                        # the mailbox was deleted or switched off
        self.assertIsNone(S.link_scope(good))


class Unix(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(f"{TMP}/s")


class Requests(unittest.TestCase):
    """The real server, on its socket."""

    @classmethod
    def setUpClass(cls):
        cls.server = threading.Thread(target=S.main, daemon=True)
        cls.server.start()
        for _ in range(100):
            if os.path.exists(f"{TMP}/s"):
                return
            time.sleep(0.05)
        raise RuntimeError("the server did not start")

    def ask(self, path, who=None, method="GET", body=None, key=KEY, **more):
        c = Unix("x")
        head = {**({"X-Insights-Key": key} if key else {}), **(who or {}), **{k.replace("_", "-"): v for k, v in more.items()}}
        try:
            c.request(method, path, body, head)
        except BrokenPipeError:
            pass                                # refused before the body was read; the answer is there all the same
        r = c.getresponse()
        out = r.status, r.read().decode("utf-8", "replace"), r
        c.close()
        return out

    def test_key(self):
        self.assertEqual(self.ask("/insights/", ANNA)[0], 200)
        for key in (None, "", "wrong", KEY + "x"):
            self.assertIn(self.ask("/insights/", ROOT, key=key)[0], (401, 403))

    def test_nobody(self):
        for path in ("/insights/", "/insights/api/tab?view=home"):
            self.assertIn(self.ask(path)[0], (401, 403))

    def test_changes_need_our_own_page(self):
        good = {"Content_Type": "application/json", "X_Insights_Csrf": "1", "Host": "mail.one.example", "Origin": "https://mail.one.example"}
        path = "/insights/api/nothing-here"
        self.assertEqual(self.ask(path, ANNA, "POST", "{}", **good)[0], 404)
        for change in ({"Content_Type": "text/plain"}, {"Content_Type": "application/x-www-form-urlencoded"}, {"X_Insights_Csrf": "0"}, {"X_Insights_Csrf": ""},
                       {"Origin": "https://evil.example"}, {"Origin": "https://mail.one.example.evil.example"}, {"Origin": "null"}, {"Origin": "http://mail.one.example"}):
            with self.subTest(change):
                self.assertEqual(self.ask(path, ANNA, "POST", "{}", **{**good, **change})[0], 403)
        self.assertEqual(self.ask(path, None, "POST", "{}", **good)[0], 403)
        self.assertEqual(self.ask(path, ANNA, "POST", "[]", **good)[0], 400)
        self.assertEqual(self.ask(path, ANNA, "POST", "x" * 40000, **good)[0], 413)

    def test_deep_json(self):
        """Also without signing in: the addresses in emails take requests from anybody. In Alpine's Python this once ended the program."""
        good = {"Content_Type": "application/json", "X_Insights_Csrf": "1"}
        for who, path in ((None, "/insights/q/x"), (ANNA, "/insights/api/nothing-here")):
            for body in ("[" * 32000, '{"a":' * 6000):
                self.assertEqual(self.ask(path, who, "POST", body, **good)[0], 400)
        self.assertEqual(self.ask("/insights/", ANNA)[0], 200)

    def test_pages_of_others(self):
        for who, path in ((ANNA, "/insights/api/mailbox?mailbox=bo@one.example"), (BOSS, "/insights/api/mailbox?mailbox=a@three.example"), (BOSS, "/insights/api/mailbox?mailbox=a@one.example.three.example"),
                          (ANNA, "/insights/api/domain?domain=one.example"), (BOSS, "/insights/api/domain?domain=three.example"), (ANNA, "/insights/api/find"), (ANNA, "/insights/api/senders"),
                          (BOSS, "/insights/api/senders"), (BOSS, "/insights/api/storage"), (ROOT, "/insights/api/storage/jobs"), (BOSS, "/insights/api/view/home?domain=three.example")):
            with self.subTest(path):
                self.assertEqual(self.ask(path, who)[0], 403)
        for role, who in (("user", ANNA), ("domainadmin", BOSS)):
            for page, tabs in S.MENU["admin"]:
                for name in [f"{page}/{t}" for t in tabs.split()] or [page]:
                    if page != "-" and not S.may_see(role, name):
                        with self.subTest(role + " " + name):
                            self.assertEqual(self.ask(f"/insights/api/view/{name}", who)[0], 404)

    def test_no_files_from_elsewhere(self):
        for path in ("/insights/static/../server.py", "/insights/static/%2e%2e/server.py", "/insights/static/server.py", "/insights/static/index.html"):
            self.assertEqual(self.ask(path, ROOT)[0], 404)

    def test_page_for_log_in_as(self):
        code, text, r = self.ask("/insights/signin/as")
        self.assertEqual(code, 403)
        self.assertIn("somebody else", text)
        self.assertNotIn("{{", text)

    def test_page_headers(self):
        _, _, r = self.ask("/insights/", ANNA)
        self.assertIn("default-src", r.getheader("Content-Security-Policy") or "")
        self.assertNotIn("unsafe-inline", (r.getheader("Content-Security-Policy") or "").split("script-src")[-1].split(";")[0])


class Stores(unittest.TestCase):
    def test_password_goes_nowhere_else(self):
        self.assertRaises(ValueError, S.fetch, "http://127.0.0.1:94280.evil.example/", b"", 1)
        self.assertRaises(ValueError, S.fetch, S.VL + "@evil.example/", b"", 1)


if __name__ == "__main__":
    unittest.main()
