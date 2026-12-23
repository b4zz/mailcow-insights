"""python3 tests/test_versions.py: which mailcow is newest, when to ask, and when administrators are told."""
import json
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(BASE, "collector"), os.path.join(BASE, "app")]
TMP = tempfile.mkdtemp()
os.environ.update(INSIGHTS_VERSIONS=f"{TMP}/versions.json", INSIGHTS_KEY_FILE="/dev/null", INSIGHTS_STORE_KEY_FILE="/dev/null", INSIGHTS_DB=f"{TMP}/insights.db", INSIGHTS_DATA=TMP)
import versions as v  # noqa: E402

R = v.parse([{"tag_name": t, "name": n, "body": b, "published_at": "2026-12-17T16:00:00Z", "draft": d, "prerelease": p} for t, n, b, d, p in (
    ("2026-12", "Feature & Security Update", "", False, False), ("2027-01", "Feature update", "* [Docs] Security reports via GitHub", False, False),
    ("2026-12a", "Feature & Security Update", "* [Web] Fix a page", False, False), ("2027-02", "Draft", "", True, False), ("2027-03", "Test", "", False, True),
    ("nightly", "", "", False, False), ("2026-11b", "Revision B", "fixes CVE-2026-1", False, False))])
assert [r["tag"] for r in R] == ["2027-01", "2026-12a", "2026-12", "2026-11b"]
assert [r["security"] for r in R] == [False, False, True, True]
assert v.compare("2027-01", R)["behind"] == 0 and v.compare("2027-01", R)["latest"] == "2027-01"
assert v.compare("2027-05", R)["behind"] == 0
x = v.compare("2026-12a", R)
assert (x["latest"], x["behind"], x["security"]) == ("2027-01", 1, False)
assert v.compare("2026-11b", R)["security"] and v.compare("2026-11b", R)["behind"] == 3       # a skipped one counts
assert "latest" not in v.compare("a1b2c3d", R) and "latest" not in v.compare("2026-12", [])

# check(): asks once a day, tries again an hour after a failure, and notices an update at the next run
v.FILE = os.environ["INSIGHTS_VERSIONS"]
v.sf.BASE = TMP
v.sf.os.fchown = lambda *a: None
have, asked = ["2026-12a"], []
tag, own = [["26.12.1", "a" * 40]], [True]
v.installed, v.newest_tag, v.has_commit = lambda: have[0], lambda: tag[0], lambda c: own[0]


def answer(ok):
    def f():
        asked.append(1)
        if not ok:
            raise OSError("no answer")
        return R
    return f


def saved():
    return json.load(open(v.FILE))


t0 = time.mktime((2027, 1, 12, 5, 0, 0, 0, 0, -1))
quiet = lambda *a: None  # noqa: E731
v.fetch = answer(False)
v.check(t0, quiet); v.check(t0 + 300, quiet)
assert len(asked) == 1 and "latest" not in saved()["mailcow"]
v.fetch = answer(True)
v.check(t0 + 3700, quiet); v.check(t0 + 4000, quiet); v.check(t0 + 20 * 3600, quiet)
assert len(asked) == 2 and saved()["mailcow"]["behind"] == 1 and saved()["found"] == {"tag": "2027-01", "at": int(t0 + 3700)}
v.check(t0 + 86400, quiet)
assert len(asked) == 3 and saved()["found"]["at"] == int(t0 + 3700)
v.fetch = answer(False)
v.check(t0 + 2 * 86400, quiet)
assert saved()["mailcow"]["behind"] == 1                                                       # keeps the last answer
have[0] = "2027-01"
v.check(t0 + 2 * 86400 + 300, quiet)
assert saved()["mailcow"]["behind"] == 0 and "found" not in saved()


# Insights itself: a failure is never "up to date", and does not disturb the question about mailcow
def fails(*a):
    raise OSError("unreachable")


t1 = t0 + 5 * 86400
v.fetch, asked[:] = answer(True), []
assert saved()["insights"]["newer"] is False
v.newest_tag = fails
v.check(t1, quiet)
assert saved()["insights"]["checked"] < t1 and saved()["asked"]["mailcow"]["checked"] == int(t1)
v.newest_tag, own[0] = lambda: ["27.01.1", "b" * 40], False
v.check(t1 + 300, quiet)
assert saved()["insights"]["latest"] == "26.12.1"                                               # not yet asked again
v.check(t1 + 3700, quiet)
assert saved()["insights"]["latest"] == "27.01.1" and saved()["insights"]["newer"] and len(asked) == 1
v.has_commit = fails
v.check(t1 + 4000, quiet)
assert "newer" not in saved()["insights"]
v.installed = fails                                                                            # no version file: still once a day
for i in range(12):
    v.check(t1 + 86400 + i * 300, quiet)
assert len(asked) == 2 and "latest" not in saved()["mailcow"]
for junk in ("[]", "null", "{broken", '{"asked": 7}', '{"asked": {"mailcow": 7}}'):
    open(v.FILE, "w").write(junk)
    v.check(t1, quiet)

# The real questions to git
import subprocess  # noqa: E402


def run(where, *args):
    return subprocess.run(["git", "-C", where, "-c", "user.name=t", "-c", "user.email=t@example.org", *args], check=True, capture_output=True, text=True).stdout.strip()


import importlib.util  # noqa: E402
real = importlib.util.spec_from_file_location("real_versions", v.__file__)
w = importlib.util.module_from_spec(real)
real.loader.exec_module(w)
up, copy = f"{TMP}/up", f"{TMP}/copy"
os.mkdir(up)
run(up, "init", "-q", "-b", "main")
run(up, "commit", "-q", "--allow-empty", "-m", "one")
run(TMP, "clone", "-q", up, copy)
w.INSIGHTS = copy
assert w.newest_tag() is None
run(up, "tag", "26.12.9")
for other in ("v9.0.0", "2027.01.1", "27.1.1", "27.13.1", "27.01", "27.01.0", "27.01.01", "27.01.1-test", "v27.01.1", "before-27.01.1"):
    run(up, "tag", other)
assert w.newest_tag()[0] == "26.12.9" and w.has_commit(w.newest_tag()[1])
run(up, "commit", "-q", "--allow-empty", "-m", "two")
assert w.newest_tag()[0] == "26.12.9"                                                           # a commit is not a version
run(up, "tag", "-a", "26.12.10", "-m", "x")
assert w.newest_tag() == ["26.12.10", run(up, "rev-parse", "HEAD")] and not w.has_commit(w.newest_tag()[1])
run(copy, "fetch", "-q", "--tags"); run(copy, "checkout", "-q", "26.12.10")                      # installed from a tag, no branch
assert w.has_commit(w.newest_tag()[1])
run(up, "tag", "27.01.1")
assert w.newest_tag()[0] == "27.01.1"                                                        # a new year, and the number starts again
run(copy, "remote", "set-url", "origin", f"{TMP}/gone")
for question in (w.newest_tag, lambda: (setattr(w, "INSIGHTS", TMP), w.has_commit("a" * 40))):
    try:
        question()
    except OSError:
        continue
    raise AssertionError("a failure went unnoticed")

# The email: next morning, or at once for security; administrators only; once per version
import notifier as N  # noqa: E402
cfg = {**N.store.config(), "tz": "UTC", "hour": 7}
found = 1799989200 // 86400 * 86400 + 5 * 3600                                                  # 05:00 UTC


def state(**m):
    json.dump({"checked": found, "found": {"tag": "2027-01", "at": found}, "mailcow": {"installed": "2026-12a", "latest": "2027-01", "behind": 1, "security": False, **m}},
              open(v.FILE, "w"))
    N.notify._files.clear()


state()
assert N.version_alert(cfg, found + 60) == [] and N.version_alert(cfg, found + 2 * 3600 - 60) == []
a = N.version_alert(cfg, found + 2 * 3600 + 60)
assert len(a) == 1 and N.version_alert(cfg, found + 40 * 86400)[0]["key"] == a[0]["key"]
A = N.notify.alerts
assert A.in_scope(a[0], "admin", None) and not A.in_scope(a[0], "domainadmin", ["example.org"]) and not A.in_scope(a[0], "user", ["example.org"])


class Ctx:
    role, domains, login = "admin", None, "admin"
    prefs = {"alerts": {"on": True, "level": "critical"}}


assert N.notify.alerts_for(Ctx, a) == []
state(security=True)
b = N.version_alert(cfg, found + 60)
assert len(b) == 1 and N.notify.alerts_for(Ctx, b) == b
sent = []
N.deliver = lambda ctx, make, kind, test=False: sent.append(1) or True
for i in range(0, 20 * 86400, 7200):
    N.check_alerts(Ctx, b, found + i)
assert len(sent) == 1
N.check_alerts(Ctx, [], found + 21 * 86400)                                                    # updated: no "back to normal" email
assert len(sent) == 1
state(latest="2027-01\" onclick=x")
assert N.version_alert(cfg, found + 86400) == []
state(behind=0)
assert N.version_alert(cfg, found + 86400) == []
own_version = N.notify.own_version
assert own_version({}, found) is None and own_version({"checked": found}, found) is None
assert own_version({"checked": found, "latest": "26.12.1", "newer": False}, found + 60) == ""
assert own_version({"checked": found, "latest": "26.12.1", "newer": False}, found + 30 * 86400) is None    # not lately
assert own_version({"checked": found, "latest": "26.12.2", "newer": True}, found + 60) == "26.12.2"
assert own_version({"checked": found, "latest": "<b>", "newer": True}, found + 60) is None
print("versions: ok")
