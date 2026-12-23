"""Is there a newer mailcow, or a newer Insights? Part of the health checks (health_checks.py).

What is installed is read at every run, so a notice disappears within minutes of an update. What is available is asked
once a day: GitHub for mailcow's releases, and Insights' own git repository for its version tags (26.12.1). Neither needs an
account, and the requests say nothing about this server but its address. The answer is kept in state/mailcow/versions.json,
which the app and the notifier read. Nothing is ever updated from here.
"""
import json
import os
import re
import subprocess
import time
import urllib.request

import safe_files as sf

INSIGHTS = "/opt/mailcow-insights"
APP_INFO = "/opt/mailcow-dockerized/data/web/inc/app_info.inc.php"
FILE = f"{INSIGHTS}/state/mailcow/versions.json"
RELEASES = "https://api.github.com/repos/mailcow/mailcow-dockerized/releases?per_page=30"
APP_UID = 101
HOUR = 4             # asked at the first run after this hour (server time), in time for the morning's emails
RETRY = 3600         # after a failed attempt
TAG = re.compile(r"(20\d\d)-(\d\d)([a-z]?)")
OWN_TAG = re.compile(r"refs/tags/((\d\d)\.(0[1-9]|1[0-2])\.([1-9]\d{0,3}))(\^\{\})?")     # year, month, number


def order(tag):
    """2026-12a -> ("2026", "12", "a"), which sorts by age; None for anything else, such as a nightly build."""
    m = TAG.fullmatch(tag or "")
    return m.groups() if m else None


def security(release, title=None):
    """Do the title or the notes say that it fixes something about security? Changes to the documentation do not count."""
    lines = [(release.get("name") or "") if title is None else title] + (release.get("body") or "").splitlines()
    return any(re.search(r"\bsecurity\b|\bCVE-\d", x, re.I) and not re.match(r"\s*[*-]\s*\[docs\]", x, re.I) for x in lines)


def parse(releases):
    """What matters of GitHub's answer, newest first. A revision (2026-12a) repeats the title of its month, which says
    nothing about the revision itself, so only what it adds to that title counts."""
    good = [r for r in releases if order(r.get("tag_name")) and not r.get("draft") and not r.get("prerelease")]
    titles = {r["tag_name"]: r.get("name") or "" for r in good}

    def own_title(r):
        month = titles.get(r["tag_name"][:7], "")
        return (r.get("name") or "").replace(month, "") if month and r["tag_name"][7:] else r.get("name") or ""
    out = [{"tag": r["tag_name"], "date": (r.get("published_at") or "")[:10], "security": security(r, own_title(r))} for r in good]
    return sorted(out, key=lambda r: order(r["tag"]), reverse=True)


def compare(installed, releases):
    """The newest release and what lies between it and the installed one; without "latest" the two cannot be compared."""
    out = {"installed": installed}
    if not order(installed) or not releases:
        return out
    newer = [r for r in releases if order(r["tag"]) > order(installed)]
    return {**out, "latest": newer[0]["tag"] if newer else installed, "date": newer[0]["date"] if newer else "",
            "behind": len(newer), "security": any(r["security"] for r in newer)}


def installed():
    m = re.search(r'\$MAILCOW_GIT_VERSION\s*=\s*"([^"]*)"', open(APP_INFO).read())
    return m.group(1) if m else ""


def fetch():
    req = urllib.request.Request(RELEASES, headers={"User-Agent": "mailcow-insights", "Accept": "application/vnd.github+json"})
    # A fixed address.
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    with urllib.request.urlopen(req, timeout=15) as r:  # nosec B310
        return parse(json.loads(r.read(5_000_000)))


def git(*args):
    return subprocess.run(["git", "-C", INSIGHTS, *args], capture_output=True, text=True, timeout=30,
                          env={**os.environ, "HOME": "/root", "GIT_TERMINAL_PROMPT": "0"})


def newest_tag():
    """[version, commit] of the newest release of Insights, without fetching it; None if there is no release yet."""
    r = git("ls-remote", "--tags", "origin")
    if r.returncode:
        raise OSError(r.stderr.strip()[-200:] or "git could not reach the repository")
    found = {}
    for line in r.stdout.splitlines():
        commit, _, ref = line.partition("\t")
        m = OWN_TAG.fullmatch(ref)
        if m and re.fullmatch(r"[0-9a-f]{40,64}", commit):
            entry = found.setdefault(tuple(map(int, m.group(2, 3, 4))), [m.group(1), commit])
            if m.group(5):      # the commit behind an annotated tag
                entry[1] = commit
    return found[max(found)] if found else None


def has_commit(commit):
    """Is that commit part of what is installed here? A commit that git has never seen is not."""
    if git("rev-parse", "--verify", "HEAD").returncode:
        raise OSError("git cannot read the installed version")
    return git("merge-base", "--is-ancestor", commit, "HEAD").returncode == 0


def due(old, now):
    day = time.strftime("%Y-%m-%d", time.localtime(now - HOUR * 3600))
    return day != old.get("day") and now - old.get("tried", 0) >= RETRY, day


def ask(old, now, name, question, log):
    """The daily question to one place. After a failure the last answer stays, and it is asked again in an hour."""
    new = {k: old[k] for k in ("day", "tried", "checked", "answer") if k in old}
    yes, day = due(old, now)
    if yes:
        new["tried"] = now
        try:
            new.update(answer=question(), checked=now, day=day)
        except Exception as e:
            log(f"versions: asking for {name} failed: {e}")
    return new


def releases():
    found = fetch()
    if not found:
        raise ValueError("no releases in GitHub's answer")
    return found


def attempt(what, otherwise, name, log):
    try:
        return what()
    except Exception as e:
        log(f"versions: {name}: {e}")
        return otherwise


def check(now=None, log=print):
    now = int(now or time.time())
    try:
        old = sf.read_json(FILE)
        asked = {k: v for k, v in old.get("asked", {}).items() if isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        old, asked = {}, {}
    asked = {"mailcow": ask(asked.get("mailcow", {}), now, "mailcow's releases", releases, log),
             "insights": ask(asked.get("insights", {}), now, "a newer Insights", newest_tag, log)}
    # Nothing below may stop this from being saved: it would be asked again at every run.
    new = {"asked": asked, "checked": asked["mailcow"].get("checked", 0),
           "mailcow": compare(attempt(installed, "", "reading mailcow's version failed", log), asked["mailcow"].get("answer") or [])}
    tag = asked["insights"].get("answer")
    has = attempt(lambda: has_commit(tag[1]), None, "comparing Insights failed", log) if tag else None
    # Without "newer" the two could not be compared.
    new["insights"] = {"checked": asked["insights"].get("checked", 0), **({"latest": tag[0], "newer": not has} if has is not None else {})}
    # Since when the newest version is known, which decides when its email goes out.
    latest = new["mailcow"].get("latest") if new["mailcow"].get("behind") else None
    if latest:
        found = old.get("found") or {}
        new["found"] = found if found.get("tag") == latest else {"tag": latest, "at": now}
    if new != old:
        sf.write_json(FILE, new, 0, APP_UID, 0o640)
