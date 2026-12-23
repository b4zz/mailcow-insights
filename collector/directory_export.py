#!/usr/bin/env python3
"""Exports who-is-who and the recent quarantine from mailcow's database for Insights notifications.

Runs on the host with the other collectors (it reads mailcow's database through `docker exec`,
like they do), so no Insights container ever holds a database password. Writes two files that
only the Insights app user (uid 101) can read:

  state/mailcow/directory.json   domains, mailboxes with quota use and how the account is protected (dates and yes/no only,
                                 never a password, key or recovery address), admins and domain admins
  state/mailcow/quarantine.json  quarantined messages from the last 35 days (rspamd symbols, no message bodies)
"""
import base64
import hashlib
import json
import os
import re
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import safe_files as sf  # noqa: E402
from health_checks import redis  # noqa: E402
from mail_stats import mysql  # noqa: E402

OUT_DIR = "/opt/mailcow-insights/state/mailcow"
APP_UID = 101
MAILCOW_CONF = "/opt/mailcow-dockerized/mailcow.conf"
KEEP_DAYS = 35
ACTIONS_CONF = "/opt/mailcow-dockerized/data/conf/rspamd/local.d/actions.conf"
# Symbols that make a quarantined message dangerous to open, whatever its score.
DANGER = {
    "virus": re.compile(r"^(VIRUS_FOUND|CLAM_VIRUS.*|.*_VIRUS)$"),
    "phishing": re.compile(r"^(PHISHING|PHISHED_.*|SPOOF_DISPLAY_NAME)$"),
    "attachment": re.compile(r"^(MIME_BAD_EXTENSION|MIME_DOUBLE_BAD_EXTENSION|MIME_BAD_ATTACHMENT|MIME_EXE_IN_GEN_SPLIT_RAR|MIME_ARCHIVE_IN_ARCHIVE|OLETOOLS.*|MAILCOW_OLEFY.*)$"),
}


def unescape(value):
    """Undoes mariadb's batch-mode escaping (\\t, \\n, \\\\, \\0) and flattens line breaks."""
    out, i = [], 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            out.append({"t": " ", "n": " ", "0": "", "\\": "\\"}.get(value[i + 1], value[i + 1]))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out).strip()


def write(name, data):
    sf.write_json(os.path.join(OUT_DIR, name), data, 0, APP_UID, 0o640, separators=(",", ":"))


def spam_defaults():
    """mailcow's server-wide Junk ("add header") and reject scores."""
    out = {"low": 8.0, "high": 15.0}
    try:
        for line in open(ACTIONS_CONF):
            m = re.match(r"\s*(add_header|reject)\s*=\s*([0-9.]+)", line)
            if m:
                out["low" if m.group(1) == "add_header" else "high"] = float(m.group(2))
    except OSError:
        pass
    return out


def symbols(b64):
    """(flags, top symbols) from a quarantine row's rspamd result."""
    try:
        syms = json.loads(base64.b64decode(b64 or ""))
    except ValueError:
        return [], []
    flags, top = set(), []
    for sym in syms if isinstance(syms, list) else []:
        name, score = str(sym.get("name", "")), float(sym.get("score") or 0)
        for flag, rx in DANGER.items():
            if rx.match(name):
                flags.add(flag)
        if abs(score) >= 0.5:
            top.append([name, round(score, 2)])
    top.sort(key=lambda t: -abs(t[1]))
    return sorted(flags), top[:15]


def webmail_languages():
    """{mailbox: "da"} for everyone who chose a language in SOGo, the webmail; emails are written in it."""
    codes = {"danish": "da", "german": "de", "english": "en"}
    try:
        rows = mysql("SELECT c_uid, JSON_UNQUOTE(JSON_EXTRACT(c_defaults, '$.SOGoLanguage')) FROM sogo_user_profile "
                     "WHERE JSON_VALID(c_defaults)")
    except Exception as e:      # only a nicety; the export itself matters more
        print(f"webmail languages: {e}")
        return {}
    return {u.lower(): codes[v.lower()] for u, v in rows if v.lower() in codes}


def account_security():
    """{login: {...}} for the safety suggestions: when the password was changed, and which protections are set up."""
    try:
        can_reset = all(redis("GET", k).strip() for k in ("PW_RESET_FROM", "PW_RESET_SUBJ"))
    except Exception as e:  # only the recovery suggestion depends on it
        print(f"password reset setting: {e}", flush=True)
        can_reset = False
    tfa = {u.lower() for (u,) in mysql("SELECT DISTINCT username FROM tfa WHERE active = 1")}
    passkey = {u.lower() for (u,) in mysql("SELECT DISTINCT username FROM fido2 WHERE active = 1")}
    out = {}
    for user, source, changed, created, recovery, may in mysql(
        "SELECT m.username, m.authsource, COALESCE(JSON_UNQUOTE(JSON_EXTRACT(m.attributes, '$.passwd_update')), '0'), "
        "COALESCE(UNIX_TIMESTAMP(m.created), 0), "
        "COALESCE(JSON_UNQUOTE(JSON_EXTRACT(m.attributes, '$.recovery_email')), '') NOT IN ('', 'null'), COALESCE(a.pw_reset, 0) "
        "FROM mailbox m LEFT JOIN user_acl a ON a.username = m.username"
    ):
        out[user.lower()] = {"tfa": user.lower() in tfa, "passkey": user.lower() in passkey,
                             "local": source == "mailcow",  # else the password lives in LDAP or an identity provider
                             "password": moment(changed), "created": int(float(created)),
                             "recovery": recovery == "1", "can_recover": can_reset and may == "1"}
    return out, tfa, passkey


def moment(value):
    """mailcow stores the password date as a date and time, or as a number for new mailboxes; 0 when it has none."""
    if re.fullmatch(r"\d+(\.\d+)?", value):
        return int(float(value))
    try:
        return int(time.mktime(time.strptime(value[:19], "%Y-%m-%d %H:%M:%S")))
    except ValueError:
        return 0


def mark_known(items):
    """Sets "known" on quarantined messages whose sender the mailbox already has mail from, outside Trash and Junk.
    Looked up once per message, in the mail overview that mailbox_scan keeps."""
    from mailbox_scan import CACHE, CONTENT, kind_of
    try:
        before = {it["id"]: it["known"] for it in sf.read_json(os.path.join(OUT_DIR, "quarantine.json"))["items"] if "known" in it}
    except (OSError, ValueError, KeyError):
        before = {}
    todo = {}
    for it in items:
        if it["id"] in before:
            it["known"] = before[it["id"]]
        else:
            todo.setdefault(it["rcpt"], []).append(it)
    for rcpt, new in todo.items():
        path = f"{CACHE}/{hashlib.sha256(rcpt.encode()).hexdigest()[:32]}.sqlite"
        if not os.path.exists(path):
            continue  # no overview yet: try again next time
        try:
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            try:
                for it in new:
                    it["known"] = any(kind_of(f) in CONTENT for (f,) in db.execute(
                        "SELECT DISTINCT folder FROM msgs WHERE addr = ?", (it["sender"].lower(),)))
            finally:
                db.close()
        except sqlite3.Error as e:
            print(f"known senders: {e}", flush=True)


def main():
    sf.folder(OUT_DIR, 0, APP_UID, 0o750)
    hostname = next((l.split("=", 1)[1].strip() for l in open(MAILCOW_CONF) if l.startswith("MAILCOW_HOSTNAME=")), "")

    domains = [{"domain": d.lower(), "active": a == "1"} for d, a in mysql("SELECT domain, active FROM domain ORDER BY domain")]
    mailboxes = []
    for user, name, dom, quota, active, used, msgs, qn, qc in mysql(
        "SELECT m.username, m.name, m.domain, m.quota, m.active, COALESCE(q.bytes, 0), COALESCE(q.messages, 0), "
        "COALESCE(JSON_UNQUOTE(JSON_EXTRACT(m.attributes, '$.quarantine_notification')), 'never'), "
        "COALESCE(JSON_UNQUOTE(JSON_EXTRACT(m.attributes, '$.quarantine_category')), 'reject') "
        "FROM mailbox m LEFT JOIN quota2 q ON q.username = m.username ORDER BY m.username"
    ):
        mailboxes.append({"username": user.lower(), "name": "" if name == "NULL" else unescape(name), "domain": dom.lower(),
                          "quota": int(quota), "used": int(used), "messages": int(msgs), "active": active == "1",
                          "mailcow_quarantine": qn, "mailcow_quarantine_category": qc})
    levels = {}
    for obj, opt, value in mysql("SELECT object, `option`, value FROM filterconf WHERE `option` IN ('lowspamlevel', 'highspamlevel')"):
        try:
            levels.setdefault(obj.lower(), {})["low" if opt == "lowspamlevel" else "high"] = float(value)
        except ValueError:
            pass
    for m in mailboxes:
        if m["username"] in levels:
            m["spam"] = levels[m["username"]]
    langs = webmail_languages()
    for m in mailboxes:
        m["lang"] = langs.get(m["username"], "")
    safety, tfa, passkey = account_security()
    for m in mailboxes:
        m["account"] = safety.get(m["username"])
    admins = [{"username": u.lower(), "superadmin": s == "1", "active": a == "1", "tfa": u.lower() in tfa, "passkey": u.lower() in passkey}
              for u, s, a in mysql("SELECT username, superadmin, active FROM admin")]
    # Same rule as auth.php: active assignments to existing domains.
    domain_admins = {}
    for user, dom in mysql("SELECT da.username, da.domain FROM domain_admins da JOIN domain d ON d.domain = da.domain "
                           "WHERE da.active = 1 ORDER BY da.domain"):
        domain_admins.setdefault(user.lower(), []).append(dom.lower())

    items, skipped = [], 0
    for row in mysql(
        "SELECT id, COALESCE(rcpt, ''), sender, COALESCE(subject, ''), "
        "COALESCE(score, 0), action, UNIX_TIMESTAMP(created), COALESCE(qhash, ''), "
        "REPLACE(TO_BASE64(COALESCE(symbols, '')), '\\n', '') FROM quarantine "
        f"WHERE created > NOW() - INTERVAL {KEEP_DAYS} DAY ORDER BY id"
    ):
        # One unreadable row must not stop the whole export (and with it every notification).
        if len(row) != 9:
            skipped += 1
            continue
        qid, rcpt, sender, subject, score, action, created, qhash, syms = row
        items.append({"id": int(qid), "rcpt": rcpt.lower(), "sender": unescape(sender), "subject": unescape(subject),
                      "score": float(score), "action": action, "created": int(float(created)), "qhash": qhash,
                      **dict(zip(("flags", "symbols"), symbols(syms)))})

    try:
        mark_known(items)
    except Exception as e:  # a hint only; the export itself must go on
        print(f"known senders: {e}", flush=True)
    now = int(time.time())
    write("directory.json", {"generated": now, "hostname": hostname, "domains": domains, "mailboxes": mailboxes,
                             "admins": admins, "domain_admins": domain_admins, "spam_defaults": spam_defaults()})
    write("quarantine.json", {"generated": now, "items": items})
    print(f"directory: {len(mailboxes)} mailboxes, {len(admins)} admins; quarantine: {len(items)} items"
          + (f" ({skipped} unreadable rows skipped)" if skipped else ""), flush=True)


if __name__ == "__main__":
    main()
