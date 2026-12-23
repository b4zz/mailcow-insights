"""Regular cleanup: old promotions, social mail and updates go to Trash every week or month, if the user wants that.

  ask    an email lists what can go; the user approves it on a page of its own, opened from the email without signing in
  auto   it happens by itself, and an email always tells what was done

Off until a mailbox user turns it on for their own mailbox; administrators can take the feature away, not turn it on.
The choice is kept with the notification settings (kind "cleanup", see notify.py), because the emails belong to it.
The notifier keeps the schedule, and mailbox_actions.py on the host does the counting and moving. Its request files
and the log of clean-ups are in /data. Nothing is deleted for good here: mail goes to Trash and can be put back.

State, per login:  cleanup:<login>       what the notifier did: {"plan", "slot", "run", "last", "mailed", "retry"}
                   cleanup-ask:<login>   what the latest email asked, and the answer to it
                   cleanup-now:<login>   the user wants a run right away
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

import i18n
import notify
from i18n import Pairs, Words, day_month, fnum, known, low1, mark, tr, weekday

MACTIONS, MRESULTS, MJOBS = "/data/mactions", "/data/mresults", "/data/mjobs"   # mailcow-insights-mactions on the host
CATS = Pairs([("promotions", "Promotions"), ("social", "Social"), ("updates", "Updates")])
AGES = {"promotions": [90, 180, 365], "social": [90, 180, 365], "updates": [180, 365]}
AGE_TEXT = Words({90: "3 months", 180: "6 months", 365: "1 year"})
MODES = ["off", "ask", "auto"]
EVERY = ["weekly", "monthly"]
DEFAULT = {"on": False, "mode": "off", "every": "monthly", "cats": {"promotions": 180, "social": 180},
           "ages": {"promotions": 180, "social": 180, "updates": 365}, "skip": []}
SKIP_RE = re.compile(r"(list|from|domain):[^\s<>\"]{3,200}")
FINAL = ("done", "failed", "cancelled", "interrupted", "asks")


def clean(raw, now):
    """Validates the user's choice; `now` is the current one."""
    out = {**DEFAULT, **now}
    if raw.get("mode") not in MODES or raw.get("every") not in EVERY:
        raise ValueError(tr("Choose how often, and whether you want to be asked."))
    cats, skip = raw.get("cats"), raw.get("skip")
    if not isinstance(cats, dict) or not all(c in AGES and d in AGES[c] for c, d in cats.items()):
        raise ValueError(tr("That age is not available."))
    if raw["mode"] != "off" and not cats:
        raise ValueError(tr("Choose at least one kind of mail."))
    if not isinstance(skip, list) or len(skip) > 500 or not all(isinstance(k, str) and SKIP_RE.fullmatch(k) for k in skip):
        raise ValueError(tr("Up to 500 senders can be kept."))
    out.update(on=raw["mode"] != "off", mode=raw["mode"], every=raw["every"], skip=list(dict.fromkeys(skip)))
    if cats:        # turned off with nothing chosen: the last choice is kept for next time
        out["cats"] = {c: cats[c] for c, _ in CATS if c in cats}
        out["ages"] = {**out["ages"], **cats}
    return out


def request(req, wait):
    """Asks mailbox_actions on the host and waits for its answer; None when there is none in time."""
    rid = secrets.token_hex(16)
    tmp, path, res = f"{MACTIONS}/{rid}.tmp", f"{MACTIONS}/{rid}.req", f"{MRESULTS}/{rid}.res"
    with open(tmp, "w") as f:
        json.dump({**req, "time": time.time()}, f)
    os.replace(tmp, path)
    until = time.time() + wait
    while time.time() < until:
        if os.path.exists(res):
            with open(res) as f:
                out = json.load(f)
            os.remove(res)
            return out
        time.sleep(0.1)
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass
        return {"ok": False, "error": tr("The server did not pick up the request. Is mailcow-insights-mactions.path enabled?")}
    return None


def jobs(login):
    """The mailbox's cleanup log, newest first; kept by mailbox_actions."""
    try:
        with open(f"{MJOBS}/{hashlib.sha256(login.encode()).hexdigest()[:32]}.json") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def what(j, every=()):
    """What a job in the cleanup log does, in the language in use. The log itself is in English, like mailbox_actions."""
    req, text = j.get("req") or {}, j.get("what", "")
    if i18n.current() == "en" or not text:
        return text
    if req.get("action") == "restore":
        of = next((x for x in every if x["id"] == req.get("job")), None)
        text = what(of, every) if of else known(req.get("of") or "")
        return tr("Put back some of: {what}", what=text) if req.get("from") else tr("Put back: {what}", what=text)
    if req.get("action") != "trash_match":
        return known(text)
    cat = req.get("cat")
    out = dict(notify.advice.CATEGORIES).get(cat, cat) if cat else tr("Promotions, social and updates") if req.get("only") == "other" else tr("All mail")
    if req.get("key"):
        out += tr(" from {sender}", sender=req["key"].split(":", 1)[1])
    if req.get("folder") is not None:
        out += tr(" in {folder}", folder=tr("Inbox") if req["folder"] == "INBOX" else req["folder"])
    if req.get("year") is not None:
        out += tr(", from {year} and earlier", year=req["year"]) if req.get("upto") else tr(", only from {year}", year=req["year"])
    elif req.get("days") is not None:
        out += tr(", older than {age}", age=AGE_TEXT.get(req["days"], req["days"]))
    return out


def told(every):
    """The cleanup log in the language in use."""
    return every if i18n.current() == "en" else [{**j, "what": what(j, every), "message": known(j.get("message", ""))} for j in every]


def count(login, opts):
    """What would go now: {"at", "cats": {category: {"days", "messages", "bytes"}}}, without categories that have nothing."""
    res = request({"action": "count", "user": login, "skip": opts["skip"]}, 60)
    if not res or not res.get("ok"):
        raise RuntimeError((res or {}).get("error") or "counting took too long")
    cats = {c: (d, res["details"][c][str(d)]) for c, d in opts["cats"].items()}
    return {"at": res["asof"], "cats": {c: {"days": d, "messages": v[0], "bytes": v[1]} for c, (d, v) in cats.items() if v[0]}}


def total(cats):
    return sum(c["messages"] for c in cats.values()), sum(c["bytes"] for c in cats.values())


def name(cat, days):
    return tr("{cats} older than {age_text}", cats=dict(CATS)[cat], age_text=AGE_TEXT[days])


def moved(login, since, until=None):
    """(messages, bytes) that regular cleanup moved to Trash since a moment."""
    done = [j for j in jobs(login) if j["req"].get("by") and j["status"] == "done" and since <= j.get("ended", 0) < (until or time.time() + 60)]
    return sum(j.get("moved", 0) for j in done), sum(j.get("bytes", 0) for j in done)


# ---------------------------------------------------------------- the question in the email

def _sign(store, body):
    return notify._b64(hmac.new(notify._link_secret(store), b"cleanup:" + body.encode(), hashlib.sha256).digest()[:24])


def token(store, login, pid):
    body = f"{notify._b64(login.encode())}.{pid}"
    return f"{body}.{_sign(store, body)}"


def opened(store, tok):
    """(login, proposal) for a link from an email: the proposal is None when a newer email replaced it, or cleanup was
    changed since. None for a link that is not ours."""
    try:
        login64, pid, sig = tok.split(".")
        if not hmac.compare_digest(sig, _sign(store, f"{login64}.{pid}")):
            return None
        login = base64.urlsafe_b64decode(login64 + "=" * (-len(login64) % 4)).decode()
    except (ValueError, UnicodeDecodeError):
        return None
    p = store.get(f"cleanup-ask:{login}")
    return login, p if p and p["id"] == pid else None


def choice(store, login):
    """The user's current choice; "on" is false too when an administrator took the feature away."""
    return notify.effective(login, "user", store.config(), store.prefs(login))["cleanup"]


def proposal(store, login):
    """The question that still waits for an answer, or None."""
    p = store.get(f"cleanup-ask:{login}")
    return p if p and p["status"] == "open" and choice(store, login)["on"] else None


def review_path(store, login, p):
    return f"/insights/q/cleanup/{token(store, login, p['id'])}"


def answer(store, login, p, cats):
    """The user pressed a button: moves the chosen categories to Trash, or none of them. Works once."""
    key, cats = f"cleanup-ask:{login}", [c for c in p["cats"] if c in cats]
    if not choice(store, login)["on"] or not (notify.mailbox(login) or {}).get("active"):
        return {"ok": False, "error": tr("Regular cleanup is turned off for this mailbox.")}
    taken = {**p, "status": "approved" if cats else "declined", "answered": int(time.time()), "chosen": cats}
    if p["status"] != "open" or not store.swap(key, p, taken):
        return {"ok": False, "error": tr("This was answered already.")}
    if not cats:
        return {"ok": True}
    res = request({"action": "regular", "user": login, "by": "ask", "asof": p["at"], "skip": p["skip"],
                   "cats": {c: p["cats"][c]["days"] for c in cats}, "expect": {c: p["cats"][c]["messages"] for c in cats}}, 60)
    if res and not res["ok"]:
        store.swap(key, taken, p)       # nothing started: the button works again
        return res
    store.swap(key, taken, {**taken, "ids": list((res or {}).get("ids", {}).values())})
    return {"ok": True}


def review(store, login, p):
    """What the page behind the email's button shows: numbers only, since it works without signing in."""
    if not p:
        return {"state": "expired"}
    mb = notify.mailbox(login) or {}
    ids = p.get("ids") or []
    return {"state": p["status"] if p["status"] != "open" or choice(store, login)["on"] else "expired", "login": login,
            "at": p["at"], "used": mb.get("used", 0), "quota": mb.get("quota", 0), "kept": len(p["skip"]),
            "cats": [{"id": c, "name": name(c, p["cats"][c]["days"]), "messages": p["cats"][c]["messages"], "bytes": p["cats"][c]["bytes"]}
                     for c, _ in CATS if c in p["cats"]],
            "jobs": [{k: j.get(k) for k in ("what", "status", "message", "done", "total", "next")} for j in reversed(told(jobs(login))) if j["id"] in ids]}


# ---------------------------------------------------------------- for Clean up and Home

def state(store, login, summary):
    cfg = store.config()
    opts = choice(store, login)
    allowed = "cleanup" in cfg["allow"].get("user", [])
    p = proposal(store, login)
    arrived = (summary or {}).get("arrived") or {}
    month = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 30 * 86400))
    return {"allowed": allowed, **{k: opts[k] for k in ("mode", "every", "cats", "ages", "skip")}, "email": login,
            "mode": opts["mode"] if opts["on"] else "off", "options": AGES, "soon": bool(store.get(f"cleanup-now:{login}")),
            "next": notify.next_slot(opts["every"], cfg), "nexts": {e: notify.next_slot(e, cfg) for e in EVERY},
            "monthly": {c: sum(day.get(c, 0) for d, day in arrived.items() if d >= month) for c, _ in CATS},
            "review": {"url": review_path(store, login, p), "at": p["at"], "messages": total(p["cats"])[0], "bytes": total(p["cats"])[1]} if p else None}


def save(store, login, body):
    """The user's choice from Clean up."""
    cfg, saved = store.config(), store.prefs(login)
    if "cleanup" not in cfg["allow"].get("user", []):
        raise ValueError(tr("Your administrator has turned regular cleanup off."))
    data = saved["data"] if saved else cfg["defaults"]
    was = {**DEFAULT, **(data.get("cleanup") or {})}
    new = clean(body, was)
    store.set_prefs(login, "user", "", {**data, "cleanup": new})
    if new["mode"] != was["mode"]:
        store.put(f"cleanup-ask:{login}", None)     # an older email no longer fits
        store.put(f"cleanup-now:{login}", None)


# ---------------------------------------------------------------- the emails

def _date(ctx, ts):
    t = ctx.local(ts)
    return weekday(t) + {"da": " den ", "de": ", "}.get(i18n.current(), " ") + day_month(t, short=False)


def _fill(ctx, freed):
    """How full the mailbox is, and what emptying Trash makes of it."""
    m = notify.mailbox(ctx.login, ctx.dir) or {}
    if not m.get("quota"):
        return []
    now, after = 100 * m["used"] / m["quota"], 100 * max(0, m["used"] - freed) / m["quota"]
    out = [{"type": "meter", "pct": now}]
    drop = tr(", and about {after}% once Trash is emptied", after=fnum(after, ".0f")) if now - after >= 1 else ""
    return out + [{"type": "text", "text": tr("Your mailbox is {now}% full{drop}. Mail in Trash still counts until you empty "
                                              "it.", now=fnum(now, ".0f"), drop=drop)}]


STAYS = mark("Starred mail, mail you answered and the senders you chose to keep stay where they are.")


def build_ask(ctx, p, url, sample=False):
    """What can go, and a button to the page where it is approved."""
    messages, size = total(p["cats"])
    title = tr("{messages} can go", messages=notify.many(messages, 'old message'))
    rows = [{"title": name(c, p["cats"][c]["days"]), "detail": notify.many(p["cats"][c]["messages"], "message"), "value": notify.size(p["cats"][c]["bytes"])}
            for c, _ in CATS if c in p["cats"]]
    blocks = [{"type": "note", "text": tr("Example: with what your mailbox holds now. The button opens Insights.")}] if sample else []
    blocks += [{"type": "rows", "items": rows}, *_fill(ctx, size), {"type": "text", "text": tr("{value} So do receipts and mail from people.", value=tr(STAYS))}]
    return {"kind": "cleanup", "subject": tr("{title} when you say so", title=title), "title": title, "blocks": blocks,
            "intro": tr("Nothing happens unless you press the button. It opens a page where you choose what moves to Trash."),
            "button": {"label": tr("Review and clean up"), "url": url}, "settings": (tr("Change or stop the cleanup"), notify.page(ctx, "clean&tab=auto")),
            "foot": tr("The button works without signing in, for this clean-up only, until the next of these emails comes.")}


def _row(ctx, j):
    req = j["req"]
    if not req.get("by"):
        return {"title": notify.defang_remote(what(j), ctx), "detail": notify.defang_remote(known(j.get("message", "")), ctx)}
    row = {"title": name(req["cat"], req["days"])}
    if j["status"] == "done":
        stay = tr(", {j} starred or answered stayed", j=notify.n(j['stay'])) if j.get("stay") else ""
        return {**row, "detail": (tr("{j} moved to Trash", j=notify.many(j['moved'], 'message')) if j.get("moved") else tr("Nothing to move")) + stay,
                **({"value": notify.size(j["bytes"])} if j.get("bytes") else {})}
    pill, tone = {"asks": (tr("Waits for you"), "warning"), "cancelled": (tr("Cancelled"), "muted")}.get(j["status"], (tr("Not finished"), "critical"))
    return {**row, "pill": pill, "tone": tone, "detail": known(j.get("message")) or tr("It is still being tried.")}


def build_done(ctx, log, ids, upcoming, sample=False):
    """Sums up the cleanup log: the automatic run `ids`, and what else was cleaned up since the last of these emails."""
    auto = sorted((j for j in log if j["id"] in ids), key=lambda j: [c for c, _ in CATS].index(j["req"]["cat"]))
    own = [j for j in log if j["id"] not in ids]
    messages, size = sum(j.get("moved", 0) for j in auto), sum(j.get("bytes", 0) for j in auto)
    stuck = [j for j in auto if j["status"] not in ("done", "cancelled")]
    if stuck and not messages:
        title = tr("A cleanup waits for you") if any(j["status"] == "asks" for j in stuck) else tr("The automatic cleanup did not work")
    else:
        title = tr("Cleaned up: {messages} moved to Trash", messages=notify.many(messages, 'message')) if messages else tr("Your cleanup log")
    blocks = [{"type": "note", "text": tr("Example: what a first run would do with your mailbox now. Nothing was moved.")}] if sample else []
    blocks += [{"type": "rows", "title": tr("Automatic"), "items": [_row(ctx, j) for j in auto]}] if auto else []
    if own:
        blocks.append({"type": "rows", "title": tr("Also in your cleanup log"), "items": [_row(ctx, j) for j in own[:8]],
                       **({"more": (tr("See all {own}", own=len(own)), notify.page(ctx, "clean&tab=log"))} if len(own) > 8 else {})})
    blocks += _fill(ctx, size)
    return {"kind": "cleanup", "subject": title, "title": title, "blocks": blocks,
            "intro": tr("{value} The next cleanup is on {date}.", value=tr(STAYS), date=_date(ctx, upcoming)),
            "button": {"label": tr("Look and go ahead") if any(j["status"] == "asks" for j in stuck) else tr("See or put back"), "url": notify.page(ctx, "clean&tab=log")},
            "settings": (tr("Change or stop the cleanup"), notify.page(ctx, "clean&tab=auto")),
            "foot": tr("Automatic cleanup only moves mail to Trash. You can put it back until you empty Trash. This email "
                       "always comes with it.")}


def build_example(ctx):
    """For the preview and the test email: the real thing, with what the mailbox holds now."""
    opts = ctx.prefs["cleanup"]
    p = count(ctx.login, opts)
    if not p["cats"]:
        return None
    if opts["mode"] != "auto":
        return build_ask(ctx, p, notify.page(ctx, "clean&tab=auto"), sample=True)
    log = [{"id": c, "what": "", "status": "done", "moved": v["messages"], "bytes": v["bytes"], "req": {"by": "auto", "cat": c, "days": v["days"]}}
           for c, v in p["cats"].items()]
    return build_done(ctx, log, list(p["cats"]), notify.next_slot(opts["every"], ctx.cfg), sample=True)


# ---------------------------------------------------------------- the schedule (called by the notifier every 20 seconds)

RETRY = 300
LATE = 12 * 3600
GIVE_UP = 26 * 3600     # a run still being tried after this long is reported as it is


def check(store, ctx, now, deliver, log):
    """Asks, or cleans up and tells, when it is time. Nothing for mailboxes that did not turn it on."""
    key, now_key = f"cleanup:{ctx.login}", f"cleanup-now:{ctx.login}"
    opts, st = ctx.prefs["cleanup"], store.get(key)
    if not opts["on"]:
        if st is not None:
            store.put(key, None)
        return
    plan = f"{opts['mode']}:{opts['every']}"
    slot, start = notify.slot(opts["every"], ctx.cfg, now)
    if not st or st["plan"] != plan:        # just turned on or changed: starts with the next slot
        st = {"mailed": now, "last": {}, **(st or {}), "plan": plan, "slot": slot, "retry": 0}
        store.put(key, st)
    if st["retry"] > now:
        return
    if st.get("run"):
        return report(store, ctx, st, now, deliver)
    asked = store.get(now_key)
    if not asked and slot == st["slot"]:
        return
    if not asked and now - start > LATE:
        log(f"cleanup: skipped a late run for {ctx.login}")
        store.put(key, {**st, "slot": slot})
        return
    try:
        done = ask(store, ctx, opts, deliver) if opts["mode"] == "ask" else begin(store, ctx, opts, st, now)
    except (RuntimeError, OSError, ValueError, KeyError) as e:
        log(f"cleanup for {ctx.login}: {e}")
        done = False
    if done is False:
        store.put(key, {**st, "retry": now + RETRY})
        return
    store.put(key, {**st, **done, "slot": slot})
    if asked:
        store.put(now_key, None)


def ask(store, ctx, opts, deliver):
    p = count(ctx.login, opts)
    if not p["cats"]:
        store.put(f"cleanup-ask:{ctx.login}", None)
        return {}
    p.update(id=secrets.token_hex(8), status="open", skip=opts["skip"])
    if not deliver(ctx, lambda: build_ask(ctx, p, ctx.base + review_path(store, ctx.login, p)), "cleanup"):
        return False
    store.put(f"cleanup-ask:{ctx.login}", p)
    return {}


def begin(store, ctx, opts, st, now):
    """Queues an automatic run. What the previous one covered with the same choices is told to the engine, which stops
    and asks when there is far more to move than can have become old enough since."""
    same = lambda c, d: (st["last"].get(c) or {}).get("days") == d and st["last"][c].get("skip") == opts["skip"]
    res = request({"action": "regular", "user": ctx.login, "by": "auto", "asof": int(now), "skip": opts["skip"], "cats": opts["cats"],
                   "last": {c: st["last"][c]["at"] for c, d in opts["cats"].items() if same(c, d)}}, 60)
    if not res or not res["ok"]:
        raise RuntimeError((res or {}).get("error") or "no answer from the server")
    return {"run": {"ids": list(res["ids"].values()), "at": int(now), "skip": opts["skip"]}}


def report(store, ctx, st, now, deliver):
    """Once the run is finished: the email about it, unless there is nothing to tell."""
    run, every = st["run"], jobs(ctx.login)
    mine = [j for j in every if j["id"] in run["ids"]]
    if any(j["status"] not in FINAL for j in mine) and now - run["at"] < GIVE_UP:
        return
    did = lambda j: j["status"] in FINAL and st["mailed"] < j.get("ended", 0) and not (j["status"] == "cancelled" or j.get("message", "").startswith("Nothing"))
    log = [j for j in every if j in mine or did(j)]
    if any(j not in mine or j.get("moved") or j["status"] not in ("done", "cancelled") for j in log):
        if not deliver(ctx, lambda: build_done(ctx, log, run["ids"], notify.next_slot(ctx.prefs["cleanup"]["every"], ctx.cfg, now)), "cleanup"):
            store.put(f"cleanup:{ctx.login}", {**st, "retry": now + RETRY})
            return
    last = {**st["last"], **{j["req"]["cat"]: {"at": run["at"], "days": j["req"]["days"], "skip": run["skip"]} for j in mine if j["status"] == "done"}}
    store.put(f"cleanup:{ctx.login}", {**st, "run": None, "last": last, "mailed": now})
