#!/usr/bin/env python3
"""Carries out Clean up requests from Insights for the signed-in user's own mailbox.

Like the quarantine actions, the app drops a request file in data/insights/mactions/ and this script (started at
once by mailcow-insights-mactions.path) answers in mresults/:

  explore         what matches a folder, category and age, each optional (reads the cache only, changes nothing)
  set_category    put one newsletter or sender in a category of the user's choice ("" hands it back to the rules)
  rescan          refresh the overview now
  cancel          take a waiting clean-up off the queue
  retry           queue a clean-up that failed again (the same log entry, not a new one), or try one that waits for its next try right away
  confirm         go ahead with an automatic clean-up that stopped to ask
  count           what regular cleanup would take, per category and age (reads the cache only)
  senders         everyone whose mail regular cleanup would take, by company (reads the cache only)
  regular         regular cleanup: queues one trash_match per category, see "by" in match_rows

Clean-ups can take minutes, so they are queued: the answer comes at once, and the queue with what became of each
(kept for 30 days) is in data/mailbox-jobs/, one file per mailbox. Only root can change it; the app shows a copy in
data/insights/mjobs/ as the cleanup log:

  trash           move chosen messages (folder + uid, up to 500) to Trash
  trash_match     move what matches a folder, category and age to Trash, all of it or one sender's; with only "other" the
                  primary mail, receipts and sent mail among it stay. Mail newer than the page it was chosen on stays too
  merge           move everything in a mail app's own version of a default folder ("Deleted Messages") to the default
                  one, then remove the folder if it is empty and has no subfolders
  restore         put back what an earlier clean-up moved, as far as it is still in Trash; all of it or some senders only
  moved           whose mail an earlier clean-up moved and can still be put back, by company
  empty           empty the Trash or a Junk folder for good, which is what frees quota; mail newer than the page stays

A clean-up that fails is tried again by itself, see PAUSES. That is safe: each try first looks at the mailbox anew and
takes only what still matches and was there when it was asked for.

Each mailbox has one clean-up running at a time, in order, and a few mailboxes run side by side. Everything except
"empty" only moves mail, so it can be put back until Trash is emptied. Promotions, social mail and updates that are
starred or were answered stay where they are unless they were chosen one by one. Moving with doveadm does not
train the spam filter (that only happens for moves into or out of Junk by the mail app). Each request is checked here
against mailcow's export: the mailbox must be the user's own.
"""
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mailbox_scan as ms  # noqa: E402
import safe_files as sf  # noqa: E402

BASE = "/opt/mailcow-insights"
QDIR = f"{BASE}/data/insights/mactions"
RDIR = f"{BASE}/data/insights/mresults"
LINGER = 20
MAX_AGE = 120
CHUNK = 1000                                    # messages moved or deleted at once, for the progress shown
SIDE_BY_SIDE = 3                                # mailboxes cleaned up at the same time
MAX_WAITING = 50
PAUSES = (60, 300, 900, 3600)                   # seconds before a failed clean-up is tried again; after that it gives up
# Trying again does not help with these. Anything else (Dovecot restarting, a lock, a timeout) may well pass.
HOPELESS = re.compile(r"quota exceeded|over quota|permission denied|invalid mailbox name|not a valid mailbox name", re.I)
KEEP_JOBS = 200                                 # and for ms.JOB_DAYS
OTHER = ("promotions", "social", "updates")     # mail that is rarely missed
CLEANUPS = ("trash", "trash_match", "merge", "empty", "restore")
ACTIONS = ("explore", "set_category", "rescan", "cancel", "retry", "confirm", "count", "senders", "moved", "regular", *CLEANUPS)
# Regular cleanup adds: by ("auto" or "ask"), asof (ages count from then), skip (senders to leave alone), last
# (asof of the automatic run before this one) and expect (how many messages the email said would go).
FIELDS = ("action", "folder", "cat", "year", "upto", "days", "key", "only", "newest", "items", "by", "asof", "skip", "last", "expect", "job", "of", "from")
REGULAR_AGES = (90, 180, 365)
UNUSUAL = 200                                   # an automatic clean-up with more than this many unexpected messages may ask first
KEY = re.compile(r"(list|from):.{3,200}")
SKIP = re.compile(r"(list|from|domain):.{3,200}")       # senders regular cleanup leaves alone; domain: all of a company, see ms.company()
MAX_SKIP = 500


def own_mailbox(user):
    d = json.load(open(ms.DIRECTORY))
    return any(m["username"] == user and m["active"] for m in d["mailboxes"])


def count(n, what="message"):
    return f"{n:,} {what}{'' if n == 1 else 's'}"


def ms_size(v):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(v) < 1024 or unit == "TiB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024


# ---------------------------------------------------------------- the queue

LOCK = threading.RLock()                        # guards the job files and the set of mailboxes being worked on
WORKING = set()
DUE = {}                                        # mailboxes with nothing to do until a failed clean-up is tried again
SLOTS = threading.Semaphore(SIDE_BY_SIDE)


def jobs_path(user):
    return f"{ms.JOBS}/{hashlib.sha256(user.encode()).hexdigest()[:32]}.json"


def load_jobs(user):
    try:
        return sf.read_json(jobs_path(user))
    except (OSError, ValueError):
        return []


def same_as(req):
    """What makes two clean-ups the same one: everything but how new the page was."""
    return hashlib.sha256(json.dumps({k: v for k, v in req.items() if k not in ("newest", "asof", "last", "expect", "sure")}, sort_keys=True).encode()).hexdigest()[:16]


def tidy(jobs):
    """Newest first. Waiting ones always stay; finished ones go after a while, and at once when the same clean-up was
    asked for again since, unless they did something worth remembering."""
    old, out, newer = time.time() - ms.JOB_DAYS * 86400, [], set()
    for i, j in enumerate(jobs):
        if "sig" not in j:      # the messages chosen are not kept once they are moved
            j["sig"] = same_as(j["req"]) if j["req"]["action"] != "trash" or "items" in j["req"] else j["id"]
        if j["status"] not in ("waiting", "working"):
            did = j.get("before") or j["status"] == "done" and not j.get("message", "").startswith("Nothing") or j["status"] == "asks"
            if i >= KEEP_JOBS or j["at"] <= old or (j["sig"] in newer and not did):
                continue
        newer.add(j["sig"])
        out.append(j)
    return out


def save_jobs(user, jobs, path=None):
    jobs, path = tidy(jobs), path or jobs_path(user)
    sf.write_json(path, jobs, separators=(",", ":"))
    try:
        sf.write_json(os.path.join(ms.SHOWN, os.path.basename(path)), jobs, ms.APP_UID, ms.APP_UID, separators=(",", ":"))
    except OSError as e:        # only what the page shows; the clean-up itself goes on
        print(f"the cleanup log could not be shown: {e}", flush=True)
    return jobs


def take_over():
    """Once, after the update that moved the queue: before that, it was only in the folder of the app. What still waits
    there is checked like a new request."""
    if os.path.isdir(ms.JOBS):
        return
    def good(job):
        try:
            return job["status"] in ("done", "cancelled") or not problem(job["req"])
        except Exception:       # whatever is in it, it is only left out
            return False
    old = {}
    for name in sf.names(ms.SHOWN):
        if re.fullmatch(r"[a-f0-9]{32}\.json", name):
            try:
                jobs = sf.read_json(os.path.join(ms.SHOWN, name))
                old[name] = [j for j in jobs if isinstance(j, dict) and good(j)]
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                print(f"an old cleanup log was left out: {e}", flush=True)
    sf.folder(ms.JOBS, 0, 0, 0o700)
    for name, jobs in old.items():
        sf.write_json(os.path.join(ms.JOBS, name), jobs, separators=(",", ":"))


def set_job(user, jid, **values):
    with LOCK:
        jobs = load_jobs(user)
        for j in jobs:
            if j["id"] == jid:
                j.update(values)
                if j["status"] not in ("waiting", "working"):
                    j["req"].pop("items", None) if j["status"] in ("done", "cancelled") else None
        save_jobs(user, jobs)


def what(req):
    """A clean-up in words, for the log."""
    name = lambda f: "Inbox" if f == "INBOX" else f
    if req["action"] == "empty":
        return f"Empty {req['folder']}"
    if req["action"] == "restore":
        return f"Put back {'some of' if req.get('from') else ''}: {req['of']}".replace(" :", ":")
    if req["action"] == "merge":
        return f"Merge {req['folder']} into {ms.merge_target(req['folder'])}"
    if req["action"] == "trash":
        return f"{count(len(req['items']), 'chosen message')}"
    cat, key = req.get("cat"), req.get("key")
    text = cat.capitalize() if cat else "Promotions, social and updates" if req["only"] == "other" else "All mail"
    if key:
        text += f" from {key.split(':', 1)[1]}"
    text += f" in {name(req['folder'])}" if req.get("folder") is not None else ""
    if req.get("year") is not None:
        text += f", {'from ' if req['upto'] else 'only from '}{req['year']}{' and earlier' if req['upto'] else ''}"
    elif req.get("days") is not None:
        text += ", older than " + AGE_TEXT[req["days"]]
    return text


AGE_TEXT = {30: "1 month", 90: "3 months", 180: "6 months", 365: "1 year", 730: "2 years", 1095: "3 years", 1825: "5 years"}


def problem(req):
    """What is wrong with a clean-up request, before it is queued; whether the folder exists shows when it runs."""
    action, folder, newest = req["action"], req.get("folder"), req.get("newest")
    if action == "trash":
        items = req.get("items")
        if not isinstance(items, list) or not 0 < len(items) <= 500:
            return "Choose up to 500 messages."
        if not all(isinstance(i, dict) and isinstance(i.get("folder"), str) and type(i.get("uid")) is int and i["uid"] > 0 for i in items):
            return "invalid message"
        return ""
    if action == "restore":
        good = isinstance(req.get("job"), str) and isinstance(req.get("of"), str)
        return "" if good and (req.get("from") is None or req["from"] and good_skip(req["from"])) else "invalid request"
    if action == "trash_match":
        kept = [folder] if isinstance(folder, str) else ["INBOX"]
        return "" if match_rows(req, kept, kept, 0)[0] else "Choose a folder, category, age or sender first."
    if not isinstance(folder, str) or not folder:
        return "invalid folder"
    if action == "merge":
        return "" if ms.merge_target(folder) else "This folder cannot be merged."
    if ms.kind_of(folder) not in ("trash", "junk"):
        return "Only Trash and Junk folders can be emptied here."
    return "" if type(newest) is int and newest >= 0 else "invalid request"


def enqueue(user, req, again=""):
    """again: the id of the failed clean-up this is, which then keeps its place in the log instead of getting a second one."""
    req = {k: req[k] for k in FIELDS if req.get(k) is not None}
    wrong = problem(req)
    if wrong:
        return {"ok": False, "error": wrong}
    with LOCK:
        jobs = load_jobs(user)
        waiting = [j for j in jobs if j["status"] in ("waiting", "working")]
        sig = same_as(req)
        if any(j.get("sig") == sig for j in waiting):
            return {"ok": False, "error": "This is already in the queue."}
        if len(waiting) >= MAX_WAITING:
            return {"ok": False, "error": "There are a lot of clean-ups waiting. Add more when some are done."}
        jobs = [j for j in jobs if j["id"] != again]
        jobs.insert(0, {"id": again or secrets.token_hex(8), "at": int(time.time()), "what": what(req), "status": "waiting",
                        "req": req, "sig": sig})
        save_jobs(user, jobs)
        start_worker(user)
    return {"ok": True, "id": jobs[0]["id"], "message": "Added to the cleanup log. You can leave this page; it carries on."}


def start_worker(user):
    with LOCK:
        DUE.pop(user, None)
        if user not in WORKING:
            WORKING.add(user)
            threading.Thread(target=work, args=(user,)).start()


def next_job(jobs, now):
    """(the clean-up to do now, or None; when to look again, or 0). Oldest first; others go ahead of one that waits for
    its next try, except those that count on it being done: emptying Trash, and merging folders."""
    held = [j for j in reversed(jobs) if j["status"] == "waiting" and j.get("next", 0) > now]
    for j in reversed(jobs):
        if j["status"] != "waiting" or j in held:
            continue
        ordered = j["req"]["action"] == "merge" or j["req"]["action"] == "empty" and ms.kind_of(j["req"]["folder"]) == "trash"
        if not (ordered and any(jobs.index(h) > jobs.index(j) for h in held)):
            return j, 0
    return None, min((j["next"] for j in held), default=0)


def failed(user, job, error, got=0):
    """Plans the next try of a clean-up, or gives up. One that got part of the way starts counting anew (for a day at most)."""
    error = error.strip().rstrip(".") + "."
    tries = 1 if got and time.time() - job["at"] < 86400 else job.get("tries", 0) + 1
    moved = job.get("before", 0) + got
    if tries > len(PAUSES) or HOPELESS.search(error):
        text = error if HOPELESS.search(error) else f"Gave up after {tries} tries. Last problem: {error}"
        set_job(user, job["id"], status="failed", ended=int(time.time()), tries=tries, before=moved, next=0,
                message=text + (f" {count(moved)} had been done." if moved else ""))
        return
    set_job(user, job["id"], status="waiting", tries=tries, before=moved, message=error,
            next=int(time.time()) + PAUSES[tries - 1])


def work(user):
    """Carries out one mailbox's clean-ups until none is left that can be done now."""
    while True:
        with SLOTS:
            with LOCK:
                job, again = next_job(load_jobs(user), time.time())
                if not job:
                    WORKING.discard(user)
                    if again:
                        DUE[user] = again
                    return
                set_job(user, job["id"], status="working", started=int(time.time()), next=0, done=0, total=0)
            got = [0]

            def progress(n, of):
                got[0] = n
                set_job(user, job["id"], done=n, total=of)
            try:
                res = clean_up(user, job, progress, min(CHUNK, max(50, CHUNK // 4 ** job.get("tries", 0))))
            except Exception as e:
                error = (str(e) or type(e).__name__)[:300]
                print(f"{job['req']['action']} by {user}: try {job.get('tries', 0) + 1} stopped after {got[0]}: {error}", flush=True)
                failed(user, job, error, got[0])
                continue
            text = res.get("message") or res.get("error")
            if job.get("before"):
                text += f" {count(job['before'])} had been done in earlier tries."
            print(f"{job['req']['action']} by {user}: {text}", flush=True)
            more = {k: res[k] for k in ("back", "moved", "bytes", "stay") if k in res}
            if more.get("moved") and job.get("before"):
                more["moved"] += job["before"]
            set_job(user, job["id"], status="done" if res["ok"] else "asks" if res.get("asks") else "failed", message=text,
                    ended=int(time.time()), next=0, **more)


def pick_up():
    """After a restart: what was running stopped halfway and is tried again soon, what was waiting still goes ahead.
    Also the time that old entries are taken out of logs nobody adds to."""
    for name in sf.names(ms.JOBS):
        path = os.path.join(ms.JOBS, name)
        if not name.endswith(".json"):
            continue
        try:
            jobs = sf.read_json(path)
        except (OSError, ValueError):
            continue
        if len(tidy(jobs)) < len(jobs):
            jobs = save_jobs("", jobs, path)
        if not any(j["status"] in ("waiting", "working") for j in jobs):
            continue
        user = next((m["username"] for m in json.load(open(ms.DIRECTORY))["mailboxes"]
                     if m["active"] and jobs_path(m["username"]) == path), None)
        if not user:
            continue
        for j in jobs:
            if j["status"] == "working":
                failed(user, j, "The server restarted while this was running.", j.get("done", 0))
        start_worker(user)


def cancel(user, jid):
    with LOCK:
        job = next((j for j in load_jobs(user) if j["id"] == jid), None)
        if not job or job["status"] not in ("waiting", "asks"):
            return {"ok": False, "error": "It already started, so it cannot be cancelled."}
        done = job.get("before", 0)
        set_job(user, jid, status="cancelled", ended=int(time.time()), next=0,
                message=f"{count(done)} had already been done." if done else "Nothing was changed.")
    return {"ok": True, "message": "Cancelled."}


def retry(user, jid):
    with LOCK:
        jobs = load_jobs(user)
        job = next((j for j in jobs if j["id"] == jid), None)
        if job and job["status"] == "waiting" and job.get("next"):
            set_job(user, jid, next=0)
            start_worker(user)
            return {"ok": True, "message": "Trying again now."}
        if not job or job["status"] not in ("failed", "interrupted"):
            return {"ok": False, "error": "There is nothing to try again."}
        if any(j.get("sig") == job.get("sig") for j in jobs[:jobs.index(job)]):
            return {"ok": False, "error": "This clean-up has been done again since."}
        return enqueue(user, job["req"], jid)


def confirm(user, jid):
    """The user lets an automatic clean-up that stopped to ask go ahead."""
    with LOCK:
        job = next((j for j in load_jobs(user) if j["id"] == jid), None)
        if not job or job["status"] != "asks":
            return {"ok": False, "error": "This clean-up is not waiting for an answer any more."}
        set_job(user, jid, status="waiting", next=0, message="", req={**job["req"], "sure": True})
        start_worker(user)
    return {"ok": True, "message": "Going ahead. The log shows what it moves."}


def regular(user, req):
    """Queues regular cleanup: {"cats": {category: days}, "by", "asof", "skip", "last": {category: asof}, "expect": {category: messages}}."""
    cats, asof, last, expect = req.get("cats"), req.get("asof"), req.get("last") or {}, req.get("expect") or {}
    if (not isinstance(cats, dict) or not cats or not all(c in OTHER and d in REGULAR_AGES for c, d in cats.items())
            or req.get("by") not in ("auto", "ask") or type(asof) is not int or not 0 < asof <= time.time() + 60 or not isinstance(last, dict) or not isinstance(expect, dict)):
        return {"ok": False, "error": "invalid request"}
    ids, errors = {}, []
    with LOCK:      # one that still waits for an answer makes way for this one
        for j in load_jobs(user):
            if j["status"] == "asks" and j["req"].get("cat") in cats:
                set_job(user, j["id"], status="cancelled", message="Nothing was changed. A newer run took its place.")
    for cat, days in cats.items():
        res = enqueue(user, {"action": "trash_match", "cat": cat, "days": days, "only": "all", "newest": asof, "asof": asof,
                             "by": req["by"], "skip": req.get("skip") or [], "last": last.get(cat), "expect": expect.get(cat)})
        if res["ok"]:
            ids[cat] = res["id"]
        else:
            errors.append(res["error"])
    return {"ok": True, "ids": ids, "message": "The clean-up has started."} if ids else {"ok": False, "error": errors[0]}


def count_regular(user, req):
    """What regular cleanup would take now: {category: {days: [messages, bytes]}}."""
    if not good_skip(req.get("skip") or []):
        return {"ok": False, "error": "invalid sender"}
    db, lock, _ = ms.open_cache(user)
    try:
        content = [n for (n,) in db.execute("SELECT name FROM folders") if ms.kind_of(n) in ms.CONTENT]
        now, out = int(time.time()), {}
        for cat in OTHER:
            for days in REGULAR_AGES:
                where, args = match_rows({"cat": cat, "days": days, "only": "all", "newest": now, "by": "ask", "skip": req.get("skip") or []},
                                         content, content, now)
                out.setdefault(cat, {})[str(days)] = list(db.execute(
                    f"SELECT COUNT(*), COALESCE(SUM(size), 0) FROM msgs WHERE {where}", args).fetchone()) if where else [0, 0]
        return {"ok": True, "message": "Counted.", "details": out, "asof": now}
    finally:
        db.close()
        lock.close()


RECEIPTS = 3    # this many receipts or orders from a company make it worth a check


def regular_senders(user, req):
    """Who regular cleanup would take mail from with these categories and ages, the senders the user keeps included:
    [{"key", "name", "subject", "last", "addresses", "cats": {category: [messages, bytes]}, "why"}], most mail first.
    why: "answered" (there is starred or answered mail from them) or "receipts" (they also send orders or receipts)."""
    cats = req.get("cats")
    if not isinstance(cats, dict) or not cats or not all(c in OTHER and d in REGULAR_AGES for c, d in cats.items()):
        return {"ok": False, "error": "invalid request"}
    db, lock, _ = ms.open_cache(user)
    try:
        content = [n for (n,) in db.execute("SELECT name FROM folders") if ms.kind_of(n) in ms.CONTENT]
        now, out, top = int(time.time()), {}, {}
        for cat, days in cats.items():
            where, args = match_rows({"cat": cat, "days": days, "only": "all", "newest": now, "by": "ask"}, content, content, now)
            if not where:
                continue
            # With one MAX(), SQLite takes the bare columns from the newest message.
            for addr, n, size, last, name, subject in db.execute(
                    f"SELECT addr, COUNT(*), SUM(size), MAX(received), name, subject FROM msgs WHERE {where} GROUP BY addr", args):
                key = ms.company(addr) if addr else ""
                x = out.setdefault(key, {"key": key, "name": "", "subject": "", "last": 0, "addresses": set(), "cats": {}, "why": ""})
                x["addresses"].add(addr)
                got = x["cats"].setdefault(cat, [0, 0])
                got[0], got[1] = got[0] + n, got[1] + (size or 0)
                if n > top.get(key, 0):         # named after the address that sends the most
                    top[key], x["name"] = n, (name or "")[:60]
                if last >= x["last"]:
                    x["last"], x["subject"] = last, (subject or "")[:80]
        receipts = {}
        for addr, n in db.execute("SELECT addr, COUNT(*) FROM msgs WHERE cat = 'transactions' GROUP BY addr"):
            receipts[ms.company(addr)] = receipts.get(ms.company(addr), 0) + n
        for key, n in receipts.items():
            if n >= RECEIPTS and key in out:
                out[key]["why"] = "receipts"
        for (addr,) in db.execute("SELECT DISTINCT addr FROM msgs m JOIN marked k ON k.folder = m.folder AND k.uid = m.uid WHERE cat != '' AND addr != ''"):
            if ms.company(addr) in out:
                out[ms.company(addr)]["why"] = "answered"
        rows = sorted(({**x, "addresses": len(x["addresses"])} for x in out.values()), key=lambda x: -sum(v[0] for v in x["cats"].values()))
        return {"ok": True, "message": "Listed.", "details": rows}
    finally:
        db.close()
        lock.close()


# ---------------------------------------------------------------- the clean-ups

def in_parts(by_folder, progress, chunk, *command):
    """Runs a doveadm command on messages in parts: (folder, uids) of each."""
    total, done = sum(map(len, by_folder.values())), 0
    progress(0, total)
    for folder, uids in by_folder.items():
        uids = sorted(set(uids))
        for i in range(0, len(uids), chunk):
            part = uids[i:i + chunk]
            ms.doveadm(*command, "mailbox", folder, "uid", ms.uid_set(part))
            done += len(part)
            progress(done, total)
    return done


def note_moved(user, jid, rows, trash, above):
    """Remembers where in Trash the messages of a clean-up ended up, to be able to put them back: new there (uid above),
    with the size and date of a message that was to be moved. Returns how many of them can be put back."""
    db, lock, _ = ms.open_cache(user)
    try:
        wanted = {}
        for folder, _, size, received, *sender in rows:
            wanted.setdefault((size, received), []).append((folder, sender))
        for uid, size, received in db.execute("SELECT uid, size, received FROM msgs WHERE folder = ? AND uid > ? ORDER BY uid", (trash, above)).fetchall():
            if wanted.get((size, received)):
                folder, sender = wanted[size, received].pop(0)
                db.execute("INSERT OR REPLACE INTO moved VALUES (?, ?, ?, ?, ?)", (jid, uid, size, received, folder))
                db.execute("INSERT OR REPLACE INTO sentby VALUES (?, ?, ?, ?, ?, ?)", (uid, size, received, *sender))
        # What has left Trash, and the clean-ups no longer in the log, need not be remembered.
        db.execute("DELETE FROM moved WHERE NOT EXISTS (SELECT 1 FROM msgs m WHERE m.folder = ? AND m.uid = moved.uid AND m.size = moved.size)", (trash,))
        db.execute("DELETE FROM sentby WHERE uid NOT IN (SELECT uid FROM moved)")
        db.commit()
        return ms.can_go_back(db, trash).get(jid, 0)
    finally:
        db.close()
        lock.close()


STILL_THERE = ("FROM moved v JOIN msgs m ON m.folder = ? AND m.uid = v.uid AND m.size = v.size AND m.received = v.received "
               "LEFT JOIN sentby b ON b.uid = v.uid AND b.size = v.size AND b.received = v.received WHERE v.job = ?")
READ_SECONDS = 60       # for the senders of clean-ups from before they were remembered; the rest at the next request


def moved_senders(user, req):
    """Whose mail a clean-up moved, as far as it is still in Trash: {"rows": [{"key", "name", "subject", "last", "addresses",
    "messages", "bytes"}], "left": messages whose sender is still to be read}, most mail first."""
    db, lock, _ = ms.open_cache(user)
    try:
        trash = ms.trash_of({n: ms.kind_of(n) for (n,) in db.execute("SELECT name FROM folders")})
        rows = db.execute(f"SELECT v.uid, v.size, v.received, b.addr, b.name, b.subject {STILL_THERE}", (trash or "", str(req.get("id")))).fetchall()
    finally:
        db.close()
        lock.close()
    known = {r[0]: r for r in rows if r[3] is not None}
    missing, until = [r for r in rows if r[3] is None], time.time() + READ_SECONDS
    while missing and time.time() < until:
        part, missing = {r[0]: r for r in missing[:500]}, missing[500:]
        for h in ms.fetch_headers(user, trash, sorted(part)):
            uid = int(h.get("uid") or 0)
            if uid in part:
                name, addr = ms.email.utils.parseaddr(ms.decode(h.get("hdr.from") or "", 400))
                known[uid] = (*part[uid][:3], addr.lower()[:200], ms.decode(name, 120), ms.decode(h.get("hdr.subject") or ""))
        # Gone since the last look: counted with those without a sender, so that it is not asked for again.
        got = [known.setdefault(u, (*r[:3], "", "", "")) for u, r in part.items()]
        db, lock, _ = ms.open_cache(user)
        try:
            db.executemany("INSERT OR REPLACE INTO sentby VALUES (?, ?, ?, ?, ?, ?)", got)
            db.commit()
        finally:
            db.close()
            lock.close()
    out, top = {}, {}
    for _, size, received, addr, name, subject in known.values():
        key = ms.company(addr) if addr else ""
        x = out.setdefault(key, {"key": key, "name": "", "subject": "", "last": 0, "addresses": {}, "messages": 0, "bytes": 0})
        n = x["addresses"][addr] = x["addresses"].get(addr, 0) + 1
        x["messages"], x["bytes"] = x["messages"] + 1, x["bytes"] + size
        if n > top.get(key, 0):         # named after the address that sent the most
            top[key], x["name"] = n, (name or "")[:60]
        if received >= x["last"]:
            x["last"], x["subject"] = received, (subject or "")[:80]
    rows = sorted(({**x, "addresses": len(x["addresses"])} for x in out.values()), key=lambda x: -x["messages"])
    return {"ok": True, "message": "Listed.", "details": {"rows": rows, "left": len(missing)}}


def restore(user, req, trash, folders, progress, chunk):
    """Puts back what a clean-up moved, each message where it was (or the inbox, if that folder is gone)."""
    db, lock, _ = ms.open_cache(user)
    try:
        rows = db.execute(f"SELECT v.uid, v.size, v.received, v.origin, b.addr {STILL_THERE}", (trash, req["job"])).fetchall()
        if req.get("from"):     # only what these senders sent
            rows = [r for r in rows if r[4] and ms.company(r[4]) in req["from"]]
        if req.get("uids"):     # only some of them: those a corrected rule would not have chosen
            wanted = set(req["uids"])
            rows = [r for r in rows if r[0] in wanted]
        # Regular cleanup leaves them alone from now on.
        db.executemany("INSERT OR IGNORE INTO kept VALUES (?, ?)", [(r[2], r[1]) for r in rows])
        db.commit()
    finally:
        db.close()
        lock.close()
    if not rows:
        return {"ok": True, "message": "Nothing to put back; it is no longer in Trash."}
    by_origin, done = {}, 0
    for uid, _, _, origin, _ in rows:
        by_origin.setdefault(origin if origin in folders else "INBOX", []).append(uid)
    try:
        for origin, uids in by_origin.items():
            start = done
            in_parts({trash: uids}, lambda n, _: progress(start + n, len(rows)), chunk, "move", "-u", user, origin)
            done += len(uids)
    finally:
        ms.scan(user, sort=True)        # what came back is sorted into its category again
    return {"ok": True, "message": f"Put back {count(len(rows))} ({ms_size(sum(r[1] for r in rows))})."}


def clean_up(user, job, progress, chunk):
    """One clean-up from the queue; ages count from when it was asked for. Raises what may pass when tried again,
    and returns what will not."""
    req, at = job["req"], job["req"].get("asof") or job["at"]
    if not own_mailbox(user):
        return {"ok": False, "error": "This is not an active mailbox."}
    action = req["action"]
    summary, _ = ms.scan(user, sort=False, publish=False)      # the cache must match the mailbox before uids are used
    folders = {f["name"]: f for f in summary["folders"]}
    if action == "merge":
        return merge(user, folders, req["folder"])
    trash = ms.trash_of({n: f["kind"] for n, f in folders.items()})
    if action == "empty":
        if folders.get(req["folder"], {}).get("kind") not in ("trash", "junk"):
            return {"ok": False, "error": "This folder no longer exists."}
        where, args = "folder = ? AND received <= ?", (req["folder"], req["newest"])
    elif not trash:
        return {"ok": False, "error": "This mailbox has no Trash folder. Create one in your mail app first."}
    if action == "restore":
        return restore(user, req, trash, folders, progress, chunk)
    stay = above = 0
    content = [n for n, f in folders.items() if f["kind"] in ms.CONTENT]
    kept = [n for n, f in folders.items() if f["kind"] not in ("trash", "junk")]
    if action == "trash_match":
        if req.get("folder") is not None and req["folder"] not in kept:
            return {"ok": False, "error": "This folder no longer exists."}
        where, args = match_rows(req, kept, content, at)
        if not where:
            return {"ok": True, "message": "Nothing to move; it may already be gone."}
    db, lock, _ = ms.open_cache(user)
    try:
        if action == "trash":
            # Only messages the cache knows (so the uid belongs to this folder as it is now)
            rows = [r for i in req["items"] if i["folder"] in kept
                    for r in db.execute("SELECT folder, uid, size, received, addr, name, subject FROM msgs WHERE folder = ? AND uid = ?", (i["folder"], i["uid"]))]
        else:
            rows = list(db.execute(f"SELECT folder, uid, size, received, addr, name, subject FROM msgs WHERE {where}", args))
            if action == "trash_match":
                stay = db.execute(f"SELECT COUNT(*) FROM msgs WHERE {where.replace(UNMARKED, '1')}", args).fetchone()[0] - len(rows)
        above = db.execute("SELECT COALESCE(MAX(uid), 0) FROM msgs WHERE folder = ?", (trash,)).fetchone()[0]
    finally:
        db.close()
        lock.close()
    if req.get("by") == "auto" and type(req.get("last")) is int and not req.get("sure"):
        # What was old enough last time should be gone by now. A lot of it means something changed, such as how mail is sorted.
        late = sum(1 for r in rows if r[3] < req["last"] - req["days"] * 86400)
        if late > UNUSUAL and late > 2 * (len(rows) - late):
            return {"ok": False, "asks": True, "message": f"{count(len(rows))}, far more than the {len(rows) - late:,} expected. "
                                                          "Nothing was moved; have a look first."}
    if req.get("by") == "ask" and type(req.get("expect")) is int and not req.get("sure") and len(rows) > req["expect"] * 1.05 + 20:
        return {"ok": False, "asks": True, "message": f"{count(len(rows))} now, more than the {req['expect']:,} in the email. "
                                                      "Nothing was moved; have a look first."}
    by_folder = {}
    for folder, uid, *_ in rows:
        by_folder.setdefault(folder, []).append(uid)
    size = ms_size(sum(r[2] for r in rows))
    try:
        if action == "empty":
            in_parts(by_folder, progress, chunk, "expunge", "-u", user)
        elif rows:
            n = in_parts(by_folder, progress, chunk, "move", "-u", user, trash)
    finally:
        after, _ = ms.scan(user, sort=False)            # also shows what did get done when it fails halfway
        back = note_moved(user, job["id"], rows, trash, above) if action != "empty" and rows else 0
    if action == "empty":
        left = next((f["messages"] for f in after["folders"] if f["name"] == req["folder"]), 0)
        return {"ok": True, "message": f"Deleted {count(len(rows))}. {size} freed." + (f" {count(left, 'newer message')} stayed." if left else "")}
    left = f" {count(stay)} you starred or answered stayed." if stay else ""
    if not rows:
        return {"ok": True, "message": "Nothing to move." + left if left or req.get("by") else "Nothing to move; it may already be gone.", "moved": 0}
    return {"ok": True, "message": f"Moved {count(n)} ({size}) to {trash}." + left, "back": back, "moved": n, "bytes": sum(r[2] for r in rows), "stay": stay}


# Promotions, social mail and updates that were starred or answered are worth keeping.
UNMARKED = (f"NOT (cat IN ({','.join(repr(c) for c in OTHER)}) AND EXISTS (SELECT 1 FROM marked k WHERE k.folder = msgs.folder AND k.uid = msgs.uid))")


def good_skip(skip):
    return isinstance(skip, list) and len(skip) <= MAX_SKIP and all(isinstance(k, str) and SKIP.fullmatch(k) for k in skip)


def match_rows(req, kept, content, now):
    """The SQL condition for trash_match; empty when the request is not valid or not narrowed to anything. Regular
    cleanup ("by") also leaves alone the senders to skip and what was put back before."""
    got, key, only, newest = ms.match_filter(req, now), req.get("key"), req.get("only"), req.get("newest")
    if not got or only not in ("all", "other") or type(newest) is not int or newest <= 0:
        return "", ()
    folder, cat, age, age_args = got
    if key is not None and (not isinstance(key, str) or not KEY.fullmatch(key)):
        return "", ()
    by, skip = req.get("by"), req.get("skip") or []
    if by not in (None, "auto", "ask") or not good_skip(skip) or (by and (cat not in OTHER or req.get("days") not in REGULAR_AGES)):
        return "", ()
    if (folder is None and cat is None and not age and key is None) or (folder is not None and folder not in kept):
        return "", ()
    within = [n for n in (content if key is not None or cat else kept) if folder in (None, n)]
    if not within:
        return "", ()
    where, args = [f"folder IN ({','.join('?' * len(within))})", "received <= ?"], [*within, newest]
    if cat:
        where.append("cat = ?")
        args.append(cat)
    if age:
        where.append(age)
        args += age_args
    if key is not None:
        where.append(f"{ms.SENDER_KEY} = ?")
        args.append(key)
    if only == "other":
        where.append(f"cat IN ({','.join('?' * len(OTHER))})")
        args += OTHER
    where.append(UNMARKED)
    if by:
        where.append("NOT EXISTS (SELECT 1 FROM kept k WHERE k.received = msgs.received AND k.size = msgs.size)")
    if skip:
        marks = ",".join("?" * len(skip))
        where.append(f"{ms.SENDER_KEY} NOT IN ({marks}) AND company(addr) NOT IN ({marks})")
        args += [*skip, *skip]
    return " AND ".join(where), args


def merge(user, folders, name):
    target = ms.merge_target(name) if name in folders else ""   # decided here, never by the request
    if not target:
        return {"ok": False, "error": "This folder no longer exists."}
    n = folders[name]["messages"]
    if n:
        try:
            ms.doveadm("move", "-u", user, target, "mailbox", name, "all")
        except Exception:
            ms.scan(user, sort=False)   # show what did get moved
            raise
    if not any(f.startswith(name + "/") for f in folders):
        try:
            ms.doveadm("mailbox", "delete", "-u", user, "-e", "-s", name)     # -e: only if it is empty
        except RuntimeError:
            pass                        # mail arrived meanwhile; the folder stays
    after, _ = ms.scan(user, sort=False)
    left = {f["name"]: f["messages"] for f in after["folders"]}
    moved = f"Moved {count(n)} from {name} to {target}" if n else ""
    if name not in left:
        text = f"{moved} and removed the empty folder." if n else f"Removed the empty folder {name}."
    elif left[name]:
        text = f"{moved or 'Nothing moved'}. {count(left[name], 'new message')} arrived in {name} meanwhile, so it is still there."
    else:
        text = f"{moved + '. ' if n else ''}{name} is still there because it has subfolders." if any(
            f.startswith(name + "/") for f in left) else f"{moved + '. ' if n else ''}The empty folder {name} could not be removed."
    return {"ok": True, "message": text}


# ---------------------------------------------------------------- requests answered at once

def explore(user, req):
    if not ms.match_filter(req, 0):
        return {"ok": False, "error": "invalid folder, category or age"}
    db, lock, _ = ms.open_cache(user)
    try:
        names = [n for (n,) in db.execute("SELECT name FROM folders")]
        if req.get("folder") is not None and req["folder"] not in names:
            return {"ok": False, "error": "This folder no longer exists."}
        return {"ok": True, "message": "Looked through the mailbox.", "details": ms.explore(db, names, req)}
    finally:
        db.close()
        lock.close()


def set_category(user, req):
    """The user's own category for one newsletter or sender; an empty category hands it back to the rules."""
    key, cat = str(req.get("key") or ""), req.get("cat")
    if not re.fullmatch(r"(list|from):.{3,200}", key) or (cat != "" and cat not in ms.CATEGORIES):
        return {"ok": False, "error": "invalid sender or category"}
    # A waiting clean-up of a category must take the mail it was shown with, not what is put there afterwards.
    if any(j["status"] in ("waiting", "working") for j in load_jobs(user)):
        return {"ok": False, "error": "Wait until the clean-ups are done, then change the category."}
    db, lock, _ = ms.open_cache(user)
    try:
        if cat:
            db.execute("INSERT OR REPLACE INTO overrides VALUES (?, ?)", (key, cat))
        else:
            db.execute("DELETE FROM overrides WHERE k = ?", (key,))
        db.commit()
    finally:
        db.close()
        lock.close()
    ms.scan(user)                       # re-sorts and writes the overview
    name = key.split(":", 1)[1]
    return {"ok": True, "message": f"Mail from {name} now counts as {cat.capitalize()}." if cat else
            f"Mail from {name} is sorted automatically again."}


def answer(req):
    action, user = req.get("action"), str(req.get("user", "")).lower()
    if action not in ACTIONS:
        return {"ok": False, "error": "invalid request"}
    if time.time() - float(req.get("time", 0)) > MAX_AGE:
        return {"ok": False, "error": "request expired"}
    if not own_mailbox(user):
        return {"ok": False, "error": "This is not an active mailbox."}
    if action == "restore":
        job = next((j for j in load_jobs(user) if j["id"] == req.get("id")), None)
        if not job or job["req"]["action"] not in ("trash", "trash_match"):
            return {"ok": False, "error": "This clean-up is no longer in the log."}
        return enqueue(user, {"action": "restore", "job": job["id"], "of": job["what"], "from": req.get("from")})
    if action == "moved":
        return moved_senders(user, req)
    if action == "trash_match":     # only regular() may say that a clean-up is a regular one
        req = {k: v for k, v in req.items() if k not in ("by", "asof", "skip", "last")}
    if action in CLEANUPS:
        return enqueue(user, req)
    if action == "confirm":
        return confirm(user, str(req.get("id") or ""))
    if action in ("count", "senders", "regular"):
        return {"count": count_regular, "senders": regular_senders, "regular": regular}[action](user, req)
    if action in ("cancel", "retry"):
        return (cancel if action == "cancel" else retry)(user, str(req.get("id") or ""))
    if action == "explore":
        return explore(user, req)
    if action == "set_category":
        return set_category(user, req)
    ms.scan(user)
    return {"ok": True, "message": "The overview is up to date."}


def handle(name):
    path = os.path.join(QDIR, name)
    try:
        req = sf.read_json(path, 262144)
    except (OSError, ValueError):
        req = {}
    sf.remove(path)
    t = threading.Thread(target=respond, args=(name, req if isinstance(req, dict) else {}))
    t.start()
    return t


def respond(name, req):
    try:
        res = answer(req)
    except Exception as e:
        res = {"ok": False, "error": f"failed: {e}"[:300]}
    if req.get("action") not in CLEANUPS or not res["ok"]:
        print(f"{req.get('action')} by {req.get('user')}: {res.get('message') or res.get('error')}", flush=True)
    sf.write_json(os.path.join(RDIR, name[:-4] + ".res"), res, ms.APP_UID, ms.APP_UID)


def main():
    if not os.path.isdir(QDIR):
        return
    for folder in (RDIR, ms.SHOWN):
        sf.folder(folder, ms.APP_UID, ms.APP_UID, 0o700)
    take_over()
    for name in sf.names(RDIR):
        try:
            if sf.age(os.path.join(RDIR, name), time.time()) > 600:
                sf.remove(os.path.join(RDIR, name))
        except FileNotFoundError:
            pass                                # the app just took its answer
    pick_up()
    until, answering, stuck = time.time() + LINGER, [], set()
    while True:
        answering = [t for t in answering if t.is_alive()]
        with LOCK:
            for user in [u for u, t in DUE.items() if t <= time.time()]:
                start_worker(user)
        if WORKING or answering or DUE:
            until = time.time() + LINGER        # counts from the last answer, so the next click is quick too
        last = time.time() >= until             # look once more before leaving
        for name in sf.names(QDIR):
            path = os.path.join(QDIR, name)
            if name in stuck:                   # could not be taken away, so it is no request of the app
                continue
            if re.fullmatch(r"[a-f0-9]{32}\.req", name):
                answering.append(handle(name))
                until, last = time.time() + LINGER, False
                if os.path.lexists(path):
                    stuck.add(name)
                continue
            try:
                if (not name.endswith(".tmp") or sf.age(path, time.time()) > 60) and not sf.remove(path):
                    stuck.add(name)             # a folder, say: nothing of ours
            except FileNotFoundError:
                pass                            # the app just finished writing it under its real name
        if last:
            return
        time.sleep(0.1)


if __name__ == "__main__":
    main()
