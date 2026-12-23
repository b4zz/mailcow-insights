#!/usr/bin/env python3
"""Insights notifier: sends the optional quota, quarantine and statistics emails.

Runs as its own container next to the web app (same code, same uid, no listening socket).
Every 20 seconds it sends requested test emails; every 5 minutes it checks:

  quota       a mailbox in scope crossed the chosen level (then 95% and 100%); re-arms 3 points below
  quarantine  straight away (checked every 20 seconds against a once-a-minute export), or an hourly,
              daily or weekly digest of messages quarantined since the previous one
  stats       weekly (Sunday) or monthly (the 1st) report for the period that just ended
  alerts      every 2 minutes: signs of disruption, attack, compromise or domain hijack (alerts.py), each emailed
              once, with a "back to normal" note when a lasting problem clears (administrators, domain admins); and a new
              version of mailcow, once per version (administrators)
  cleanup     every week or month, for mailbox users who turned on regular cleanup: an email that asks what can go, or
              an automatic run and an email about what it did (cleanup.py; checked every 20 seconds)

Daily, weekly and monthly emails go out at the hour set by an administrator, in their time zone.
Roles and domains come from the collector's export of mailcow's database, so someone who loses
access stops getting mail within minutes. What was sent, and when, is kept in /data/insights.db.
"""
import os
import sys
import time
import traceback
from datetime import datetime, timedelta

os.environ.setdefault("INSIGHTS_KEY_FILE", "/dev/null")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleanup  # noqa: E402
import i18n  # noqa: E402
import notify  # noqa: E402
from i18n import Later, tr  # noqa: E402
import server  # noqa: E402

notify.bind(server)
store = server.STORE = notify.Store()
TEST_EVERY = 20
CHECK_EVERY = 300
ALERT_EVERY = 120
ALERT_REPEAT = {True: 3600, False: 6 * 3600}  # an alert that clears and returns within this time is not emailed again
                                              # (lasting problems such as the queue: 1 hour; one-off events: 6 hours)
STALE_DIRECTORY = 1800
# A scheduled email (summary or report) more than this late is skipped instead of sent at an odd hour, e.g. after
# the mailcow export was down for days. Quarantine messages roll into the next summary; quota warnings are never late.
LATE = 12 * 3600


def log(*args):
    print(*args, flush=True)


def deliver(ctx, make, kind, test=False):
    """Sends the email that make() builds, in the recipient's language. True when sent, None when there was nothing to
    send, False when it failed."""
    ctx.subject = ""
    try:
        subject = notify.send(ctx, make, ctx.email, test=test, store=store)
        if subject is None:
            return None
        store.log(ctx.login, kind, ctx.email, subject, "test sent" if test else "sent")
        log(f"{kind}: sent to {ctx.email} for {ctx.login}{' (test)' if test else ''}")
        return True
    except Exception as e:
        log(f"{kind}: sending to {ctx.email} for {ctx.login} failed: {e}")
        # Retried at the next check; record the failure at most once an hour so the log stays readable.
        key = f"fail:{ctx.login}:{kind}"
        if test or time.time() - (store.get(key) or 0) > 3600:
            store.log(ctx.login, kind, ctx.email, ctx.subject, "test failed" if test else "failed", str(e))
            store.put(key, time.time())
        return False


def due_key(every, cfg, now):
    """Identifies the current delivery slot; a new key means an email is due."""
    return notify.slot(every, cfg, now)[0]


def subscribers(cfg, d):
    saved = store.all_prefs()
    logins = set(saved)
    if any(cfg["defaults"][k]["on"] and k in cfg["allow"].get("user", []) for k in notify.KINDS):
        logins |= {m["username"] for m in d["mailboxes"] if m["active"]}
    for login in sorted(logins):
        ident = notify.identity(login, d)
        if not ident:
            continue
        role, domains = ident
        prefs = notify.effective(login, role, cfg, saved.get(login))
        email = notify.recipient(login, role, saved.get(login))
        if email and any(prefs[k]["on"] for k in notify.KINDS):
            yield notify.Ctx(login, role, domains, cfg, prefs, email)
        else:
            yield notify.Ctx(login, role, domains, cfg, {k: {**prefs[k], "on": False} for k in notify.KINDS}, email)


def check_quota(ctx):
    key = f"quota:{ctx.login}"
    if not ctx.prefs["quota"]["on"]:
        if store.get(key) is not None:
            store.put(key, None)
        return
    levels = notify.quota_levels(ctx.prefs["quota"]["threshold"])
    seen = store.get(key) or {}
    newly, after = [], dict(seen)
    for r in notify.quota_rows(ctx):
        box, pct = r["mailbox"], r["pct"]
        level, before = notify.quota_level(pct, levels), seen.get(box, 0)
        if level > before:
            newly.append(box)
            after[box] = level
        elif level < before and pct < before - 3:
            after[box] = level
    if newly:
        if deliver(ctx, lambda: notify.build_quota(ctx, newly=newly), "quota") is False:
            return
    if after != seen:
        store.put(key, after)


def check_quarantine(ctx, now):
    key, cursor_key = f"quarantine:{ctx.login}", f"quarantine-cursor:{ctx.login}"
    if not ctx.prefs["quarantine"]["on"]:
        if store.get(key) is not None:
            store.put(key, None)
            store.put(cursor_key, None)
        return
    items = notify.quarantine()
    top = max((it["id"] for it in items), default=0)
    every = ctx.prefs["quarantine"]["every"]
    current, start = ("instant", now) if every == "instant" else notify.slot(every, ctx.cfg, now)
    last, cursor = store.get(key), store.get(cursor_key)
    if last is None or cursor is None:
        # Just turned on: start from now instead of sending the backlog.
        store.put(key, current)
        store.put(cursor_key, top)
        return
    if current == last and every != "instant":
        return
    if every in ("daily", "weekly") and now - start > LATE:
        # Far too late for this summary (e.g. the export was down): wait for the next slot, which then includes
        # everything since the last summary, since the cursor stays where it is.
        log(f"quarantine: skipped a late {every} summary for {ctx.login}; it was due {round((now - start) / 3600)} hours ago")
        store.put(key, current)
        return
    found = notify.quarantine_items(ctx, after_id=cursor)
    if found:
        if deliver(ctx, lambda: notify.build_quarantine(ctx, found), "quarantine") is False:
            return
    store.put(key, current)
    store.put(cursor_key, max(top, cursor))


def check_stats(ctx, now):
    key = f"stats:{ctx.login}"
    if not ctx.prefs["stats"]["on"]:
        if store.get(key) is not None:
            store.put(key, None)
        return
    every = ctx.prefs["stats"]["every"]
    period = notify.last_period(every, ctx.tz, now)
    last = store.get(key)
    if last is None:
        store.put(key, period.name)  # the first report covers the next full period
        return
    due = period.end + ctx.cfg.get("hour", 7) * 3600
    if last == period.name or now < due:
        return
    if now - due > LATE:
        log(f"stats: skipped the {period.name} report for {ctx.login}; it was due {round((now - due) / 3600)} hours ago")
        store.put(key, period.name)
        return
    ctx.tips = store.get(f"tips:{ctx.login}") or {}
    tips = set()

    def make():
        msg = notify.build_stats(ctx, period)
        tips.update(msg["tips"] if msg else ())
        return msg
    if deliver(ctx, make, "stats"):
        store.put(key, period.name)
        if tips:
            store.put(f"tips:{ctx.login}", {**ctx.tips, **{t: now for t in tips}})


def check_alerts(ctx, found, now):
    key = f"alerts:{ctx.login}"
    state = store.get(key) or {"active": {}, "sent": {}}
    if not ctx.prefs["alerts"]["on"]:
        if store.get(key) is not None:
            store.put(key, None)
        return
    mine = notify.alerts_for(ctx, found)
    current = {a["key"]: a for a in mine}
    new = [a for k, a in current.items() if k not in state["active"] and now - state["sent"].get(k, 0) > ALERT_REPEAT[bool(a["state"])]]
    resolved = [{**a, "title": i18n.unpack(a["title"])} for k, a in state["active"].items() if k not in current and a.get("state")]
    if new or resolved:
        if deliver(ctx, lambda: notify.build_alerts(ctx, new, resolved), "alerts") is False:
            return  # try again next round
        for a in new:
            state["sent"][a["key"]] = now
    state["active"] = {k: {"title": i18n.pack(a["title"]), "view": a["view"], "state": a["state"]} for k, a in current.items()}
    state["sent"] = {k: t for k, t in state["sent"].items() if now - t < 7 * 86400}
    store.put(key, state)


def export_alert(d, now):
    """Without a fresh mailcow export no notification goes out, so the export stopping is itself an alert."""
    age = now - d.get("generated", 0)
    if not d.get("generated") or age <= STALE_DIRECTORY:
        return []
    return [notify.alerts.alert(
        "export", "export:stale", "critical", Later("Insights cannot read the data of {d}", d=d.get('hostname') or Later("the mail server")),
        Later("The export of mailboxes and quarantine has not run successfully for {age} hours. Until it does, quarantine "
           "summaries, quota warnings and reports are not sent.", age=round(age / 3600, 1)),
        [(Later("Last successful export"), datetime.fromtimestamp(d["generated"], notify.tz(store.config())).strftime("%Y-%m-%d %H:%M"))],
        Later("On the server, run journalctl -u mailcow-insights-export.service -n 30 to see why it fails."), None, "health")]


def run_alerts():
    cfg = store.config()
    d = notify.directory()
    now = time.time()
    subs = [ctx for ctx in subscribers(cfg, d) if ctx.role != "user"]
    if not any(ctx.prefs["alerts"]["on"] for ctx in subs):
        for ctx in subs:
            check_alerts(ctx, [], now)  # clears state for anyone who turned alerts off
        return
    found = notify.alerts.detect(now, log) + export_alert(d, now) + version_alert(cfg, now)
    if found:
        log(f"alerts: {len(found)} active: " + ", ".join(a["key"] for a in found)[:400])
    for ctx in subs:
        try:
            check_alerts(ctx, found, now)
        except Exception:
            log(f"alerts for {ctx.login} failed:")
            traceback.print_exc()


def run_checks():
    cfg = store.config()
    d = notify.directory()
    now = time.time()
    if now - d.get("generated", 0) > STALE_DIRECTORY:
        log("mailcow export is older than 30 minutes; skipping checks (is mailcow-insights-collector.timer running?)")
        return
    for ctx in subscribers(cfg, d):
        for name, fn in (("quota", lambda: check_quota(ctx)), ("quarantine", lambda: check_quarantine(ctx, now)),
                         ("stats", lambda: check_stats(ctx, now))):
            try:
                fn()
            except Exception:
                log(f"{name} check for {ctx.login} failed:")
                traceback.print_exc()


def run_instant():
    """Straight-away quarantine notices, between the five-minute checks."""
    cfg = store.config()
    d = notify.directory()
    if time.time() - d.get("generated", 0) > STALE_DIRECTORY:
        return
    now = time.time()
    for ctx in subscribers(cfg, d):
        if ctx.prefs["quarantine"]["on"] and ctx.prefs["quarantine"]["every"] == "instant":
            try:
                check_quarantine(ctx, now)
            except Exception:
                log(f"instant quarantine check for {ctx.login} failed:")
                traceback.print_exc()


def run_cleanups():
    cfg = store.config()
    d = notify.directory()
    now = time.time()
    if now - d.get("generated", 0) > STALE_DIRECTORY:
        return
    for login, saved in store.all_prefs().items():
        if (saved["data"].get("cleanup") or {}).get("on") or store.get(f"cleanup:{login}"):
            ident = notify.identity(login, d)
            if not ident or ident[0] != "user":
                continue
            ctx = notify.Ctx(login, "user", ident[1], cfg, notify.effective(login, "user", cfg, saved), login)
            try:
                cleanup.check(store, ctx, now, deliver, log)
            except Exception:
                log(f"cleanup for {login} failed:")
                traceback.print_exc()


def test_email(ctx, kind):
    try:
        msg = notify.build(ctx, kind, preview=True)
    except Exception as e:
        traceback.print_exc()
        raise RuntimeError(tr("Could not build the email: {error}", error=e))
    return msg or {"kind": kind, "subject": tr("Insights test email"), "title": tr("Test email"), "blocks": [], "button": None,
                   "intro": tr("Delivery works. There is nothing in scope for this notification right now, so the real one would not be sent yet.")}


def run_tests():
    for _, login, kind, created in store.take_tests():
        if time.time() - created > 3600 or kind not in notify.KINDS:
            continue
        ctx = notify.context_for(store, login)
        with i18n.use(notify.mail_language(store, login)):
            if not ctx:
                store.log(login, kind, "", "", "test failed", tr("Insights does not know this login yet. Try again in five minutes."))
            elif not ctx.email:
                store.log(login, kind, "", "", "test failed", tr("No delivery address saved."))
            else:
                deliver(ctx, lambda: test_email(ctx, kind), kind, test=True)


def version_alert(cfg, now):
    """A newer mailcow: one email per version. A security update is told at once, any other at the next morning's hour."""
    v = notify.versions(now)
    if not v.get("latest") or not v["behind"] or not v["found"]:
        return []
    if not v["security"] and now < notify.slot("daily", cfg, v["found"])[1] + 86400:
        return []
    names = {"latest": v["latest"], "installed": v["installed"]}
    return [{**notify.alerts.alert(
        "version", f"version:{v['latest']}", "warning",
        Later("Security update for mailcow: {latest}", **names) if v["security"] else Later("New version of mailcow: {latest}", **names),
        Later("mailcow {latest} is out and fixes security problems. This server has {installed}.", **names) if v["security"] else
        Later("mailcow {latest} is out. This server has {installed}.", **names),
        [(Later("Installed"), v["installed"]), (Later("Newest"), v["latest"]), (Later("Versions behind"), v["behind"])],
        [Later("Read the release notes first: they say what changes and whether something must be done by hand."),
         Later("Make sure that you have a recent backup."),
         Later("Run ./update.sh in /opt/mailcow-dockerized at a quiet time. Mail services restart, so mail is briefly unavailable.")],
        None, "server&tab=status"), "url": v["url"], "always": v["security"]}]


def main():
    log(f"insights notifier started; smtp {notify.SMTP_HOST}:{notify.SMTP_PORT}")
    next_check = time.time() + 30  # let the web app and exports settle after a restart
    next_alert = time.time() + 45
    while True:
        store.put("notifier:alive", time.time())
        try:
            run_tests()
        except Exception:
            traceback.print_exc()
        try:
            run_cleanups()
        except Exception:
            traceback.print_exc()
        try:
            run_instant()
        except Exception:
            traceback.print_exc()
        if time.time() >= next_alert:
            next_alert = time.time() + ALERT_EVERY
            try:
                run_alerts()
            except Exception:
                traceback.print_exc()
        if time.time() >= next_check:
            next_check = time.time() + CHECK_EVERY
            try:
                run_checks()
            except Exception:
                traceback.print_exc()
        time.sleep(TEST_EVERY)


if __name__ == "__main__":
    main()
