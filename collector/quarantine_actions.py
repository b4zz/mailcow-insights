#!/usr/bin/env python3
"""Carries out quarantine requests from Insights: preview, release, delete, or learn as spam and delete.

The Insights app has no database access, so it drops a small request file in data/insights/qactions/
and this script (started at once by mailcow-insights-qactions.path) answers it in qresults/:

  preview  reads the message from mailcow's quarantine and returns its headers, text and attachment list
           (never HTML; the browser shows plain text)
  release  mailcow's own quick release (delivers it and removes it from quarantine)
  delete   mailcow's own quick delete
  learn    what mailcow's own "Learn as spam and delete" does: rspamd learns it as spam and adds its
           fuzzy hashes (flag 11, as mailcow does), then mailcow's own quick delete removes it
Release, delete and learn take up to 25 messages per request.

Each request is checked again here against mailcow's export: the user must own the recipient mailbox,
administer its domain, or be an administrator.
"""
import base64
import email
import email.policy
import html
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import safe_files as sf  # noqa: E402
from mail_stats import MAILCOW_CONF, mysql  # noqa: E402

BASE = "/opt/mailcow-insights"
QDIR = f"{BASE}/data/insights/qactions"   # requests, written by the app
RDIR = f"{BASE}/data/insights/qresults"   # answers, read by the app
LINGER = 20  # keep watching a little after each request, so a quick second one is not missed
DIRECTORY = f"{BASE}/state/mailcow/directory.json"
RSPAMD = "mailcowdockerized-rspamd-mailcow-1"
RSPAMD_SOCK = "/var/lib/rspamd/rspamd.sock"
APP_UID = 101
MAX_AGE = 120
TEXT_LIMIT = 30000
HEADERS = ("From", "Reply-To", "To", "Cc", "Date", "Subject", "Message-ID")


def allowed(user, rcpt):
    d = json.load(open(DIRECTORY))
    if any(a["username"] == user and a["active"] for a in d["admins"]):
        return True
    if user == rcpt:
        return any(m["username"] == user and m["active"] for m in d["mailboxes"])
    return rcpt.rsplit("@", 1)[-1] in d.get("domain_admins", {}).get(user, [])


def html_text(markup):
    markup = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", markup)
    markup = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h[1-6])>", "\n", markup)
    markup = re.sub(r"(?i)<a\s[^>]*href=[\"']([^\"']+)[\"'][^>]*>", r" [\1] ", markup)
    text = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n\s*", "\n\n", text).strip()


def preview(raw):
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    headers = []
    for h in HEADERS:
        v = msg.get(h)
        if v:
            headers.append([h, str(v)[:500]])
    plain = markup = None
    attachments = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype, name = part.get_content_type(), part.get_filename()
        disp = part.get_content_disposition()
        if name or disp == "attachment" or not ctype.startswith("text/"):
            try:
                size = len(part.get_payload(decode=True) or b"")
            except Exception:
                size = 0
            attachments.append({"name": (name or "(unnamed)")[:200], "type": ctype, "size": size})
            continue
        try:
            body = part.get_content()
        except Exception:
            body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        if ctype == "text/plain" and plain is None:
            plain = body
        elif ctype == "text/html" and markup is None:
            markup = body
    text, source = (plain, "plain") if plain and plain.strip() else ((html_text(markup), "html") if markup else ("", "none"))
    if source == "plain" and re.search(r"&(#\d+|#x[0-9a-f]+|[a-z]+);", text, re.I):
        text = html.unescape(text)  # spam often puts HTML entities in its "plain" text
    text = re.sub(r"\n[ \t]*\n(\s*\n)+", "\n\n", text).strip()
    cut = len(text) > TEXT_LIMIT
    return {"headers": headers, "text": text[:TEXT_LIMIT], "truncated": cut, "source": source,
            "attachments": attachments[:50], "size": len(raw)}


def rspamc(command, raw, *flags):
    out = subprocess.run(["docker", "exec", "-i", RSPAMD, "rspamc", "-h", RSPAMD_SOCK, *flags, command],
                         input=raw, capture_output=True, timeout=60)
    return out.returncode, (out.stdout + out.stderr).decode("utf-8", "replace")


def web_address():
    """Where mailcow's web server listens on this server: (address, port), from HTTPS_BIND and HTTPS_PORT."""
    conf = {}
    with open(MAILCOW_CONF, encoding="utf-8", errors="replace") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            conf[key] = value.strip("\"' ")
    bind, port = conf.get("HTTPS_BIND", "").strip("[]"), conf.get("HTTPS_PORT", "")
    return "127.0.0.1" if bind in ("", "0.0.0.0", "::") else bind, int(port) if port.isdigit() else 443


def qhandler(action, qhash, hostname):
    """mailcow's own quick release / quick delete, as used by the links in its quarantine emails. The request stays on this
    server, so the certificate is not checked (-k): with another web server in front, mailcow's own is often self-signed."""
    address, port = web_address()
    to = f"[{address}]" if ":" in address else address
    subprocess.run(["curl", "-sk", "-o", "/dev/null", "--max-time", "30", "--noproxy", "*", "--connect-to", f"::{to}:{port}",
                    "-X", "POST", "--data", f"quick_{action}={qhash}", f"https://{hostname}/qhandler/{action}/{qhash}"],
                   capture_output=True, timeout=40)
    return not mysql(f"SELECT id FROM quarantine WHERE qhash = '{qhash}'")


DONE = {"release": "Released to the inbox.", "delete": "Deleted.", "learn": "Learned as spam and deleted."}
NOT_DONE = {"release": "{host} could not release it (are quarantine actions turned off for this mailbox?).",
            "delete": "{host} could not delete it (are quarantine actions turned off for this mailbox?).",
            "learn": "Learned as spam, but {host} could not delete it (are quarantine actions turned off for this mailbox?)."}


def one(action, qhash, user, hostname):
    cols = "REPLACE(TO_BASE64(msg), '\\n', '')" if action in ("preview", "learn") else "''"
    rows = mysql(f"SELECT COALESCE(rcpt, ''), {cols} FROM quarantine WHERE qhash = '{qhash}'")
    if not rows:
        return {"ok": False, "gone": True, "error": "This message is no longer in quarantine."}
    rcpt = rows[0][0].lower()
    if not allowed(user, rcpt):
        return {"ok": False, "error": "This message is not in a mailbox you can manage."}
    if action == "preview":
        return {"ok": True, **preview(base64.b64decode(rows[0][1]))}
    if action == "learn":
        raw = base64.b64decode(rows[0][1])
        code, out = rspamc("learn_spam", raw)
        if code != 0 and "already learned" not in out.lower():
            return {"ok": False, "error": "rspamd could not learn the message: " + out.strip()[-300:]}
        rspamc("fuzzy_add", raw, "-f", "11")  # no fuzzy hash for some messages; mailcow ignores that too
    gone = qhandler("delete" if action == "learn" else action, qhash, hostname)
    return {"ok": gone, "message": DONE[action]} if gone else {"ok": False, "error": NOT_DONE[action].replace("{host}", hostname)}


def answer(req):
    action = req.get("action")
    hashes = req.get("qhashes") if action != "preview" else [req.get("qhash")]
    if (action not in ("preview", "learn", "release", "delete") or not isinstance(hashes, list) or not 0 < len(hashes) <= 25
            or not all(re.fullmatch(r"[a-f0-9]{64}", str(h)) for h in hashes)):
        return {"ok": False, "error": "invalid request"}
    if time.time() - float(req.get("time", 0)) > MAX_AGE:
        return {"ok": False, "error": "request expired"}
    user = str(req.get("user", "")).lower()
    hostname = json.load(open(DIRECTORY)).get("hostname") or "localhost"
    if action == "preview":
        return one(action, hashes[0], user, hostname)
    results = {}
    for h in hashes:
        try:
            results[h] = one(action, h, user, hostname)
        except Exception as e:
            results[h] = {"ok": False, "error": f"failed: {e}"[:300]}
    return {"ok": all(r["ok"] for r in results.values()), "results": results}


def handle(name):
    path = os.path.join(QDIR, name)
    try:
        req = sf.read_json(path, 8192)
    except (OSError, ValueError):
        req = {}
    sf.remove(path)
    req = req if isinstance(req, dict) else {}
    try:
        res = answer(req)
    except Exception as e:
        res = {"ok": False, "error": f"failed: {e}"[:300]}
    n = len(req.get("qhashes") or []) or 1
    print(f"{req.get('action')} {n} message(s) by {req.get('user')}: "
          f"{'ok' if res.get('ok') else res.get('error') or 'some failed'}", flush=True)
    sf.write_json(os.path.join(RDIR, name[:-4] + ".res"), res, APP_UID, APP_UID)


def main():
    if not os.path.isdir(QDIR):
        return
    sf.folder(RDIR, APP_UID, APP_UID, 0o700)
    for name in sf.names(RDIR):
        try:
            if sf.age(os.path.join(RDIR, name), time.time()) > 600:
                sf.remove(os.path.join(RDIR, name))
        except FileNotFoundError:
            pass                                # the app just took its answer
    until, stuck = time.time() + LINGER, set()
    while time.time() < until:
        for name in sf.names(QDIR):
            if name in stuck:                   # could not be taken away, so it is no request of the app
                continue
            if re.fullmatch(r"[a-f0-9]{32}\.req", name):
                handle(name)
                until = time.time() + LINGER
                if os.path.lexists(os.path.join(QDIR, name)):
                    stuck.add(name)
                continue
            try:
                if (not name.endswith(".tmp") or sf.age(os.path.join(QDIR, name), time.time()) > 60):
                    if not sf.remove(os.path.join(QDIR, name)):
                        stuck.add(name)
            except FileNotFoundError:
                pass                            # the app just finished writing it under its real name
        time.sleep(0.25)


if __name__ == "__main__":
    main()
