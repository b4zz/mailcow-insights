"""Insights notifications: settings, who may get what, and the emails themselves.

Shared by the web app (settings, previews, test requests) and the notifier container
(schedules and sends). Nothing here talks to mailcow directly:

  /data/insights.db              SQLite: preferences, global settings, send state, delivery log, test queue
  /state/mailcow/directory.json  mailboxes, admins and domain admins (host collector, every 5 minutes)
  /state/mailcow/quarantine.json quarantined messages from the last 35 days, without bodies

Statistics come from VictoriaLogs and VictoriaMetrics through the server module's own helpers
(see bind()), with the same role scoping as the dashboards. Every notification is optional:
nothing is sent to anyone until they, or an administrator's default for mailboxes, turn it on.
"""
import base64
import advice
import alerts
import i18n
import hashlib
import hmac
import html
import json
import math
import secrets
import os
import re
import smtplib
import sqlite3
import threading
import time
import zlib
from advice import listing, many, n, size
from i18n import Words, cap, carry, day_month, fnum, known, low, low1, mark, month, pct, tr, weekday
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DB_PATH = os.environ.get("INSIGHTS_DB", "/data/insights.db")
DIRECTORY_FILE = os.environ.get("INSIGHTS_DIRECTORY", "/state/mailcow/directory.json")
VERSIONS_FILE = os.environ.get("INSIGHTS_VERSIONS") or os.path.join(os.path.dirname(DIRECTORY_FILE), "versions.json")
QUARANTINE_FILE = os.environ.get("INSIGHTS_QUARANTINE", "/state/mailcow/quarantine.json")
SMTP_HOST = os.environ.get("INSIGHTS_SMTP_HOST", "127.0.0.1")
SMTP_PORT = int(os.environ.get("INSIGHTS_SMTP_PORT", "25"))

KINDS = ["quota", "quarantine", "stats", "alerts", "cleanup"]
ROLES = ["user", "domainadmin", "admin"]
# Alerts are about the server and domains, so mailbox users never get them.
# Regular cleanup (cleanup.py) is the other way round: for mailbox users only, and turned on by nobody but them.
ROLE_KINDS = {"user": ["quota", "quarantine", "stats", "cleanup"], "domainadmin": KINDS[:4], "admin": KINDS[:4]}
ALERT_LEVELS = ["all", "critical"]
THRESHOLDS = [80, 85, 90, 95]
QUARANTINE_EVERY = ["instant", "hourly", "daily", "weekly"]
QUARANTINE_WHAT = ["held", "all"]
STATS_EVERY = ["weekly", "monthly"]

EMAIL_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")

DEFAULT_PREFS = {
    "quota": {"on": False, "threshold": 90},
    "quarantine": {"on": False, "every": "daily", "what": "held"},
    "stats": {"on": False, "every": "monthly"},
    "alerts": {"on": False, "level": "all"},
    "cleanup": {"on": False, "mode": "off", "every": "monthly", "cats": {"promotions": 180, "social": 180},
                "ages": {"promotions": 180, "social": 180, "updates": 365}, "skip": []},   # chosen under Clean up, see cleanup.save()
}
DEFAULT_CONFIG = {
    "from": "",            # empty: postmaster@<the mail server's own domain>
    "from_name": "Insights",
    "tz": "Europe/Copenhagen",
    "hour": 7,             # local hour for daily, weekly and monthly emails
    "lang": "en",          # for people who have not chosen a language, here or in their webmail
    "allow": {r: list(ROLE_KINDS[r]) for r in ROLES},
    "known": list(KINDS),  # kinds that existed when the settings were saved; newer ones are allowed by default
    # Applied to mailboxes that have never saved their own choice. Off by default: opt-in.
    "defaults": json.loads(json.dumps(DEFAULT_PREFS)),
}

S = None  # the server module, for its query helpers and constants


def bind(server_module):
    global S
    S = server_module
    alerts.bind(server_module)


# ---------------------------------------------------------------- store

SCHEMA = """
CREATE TABLE IF NOT EXISTS prefs (login TEXT PRIMARY KEY, role TEXT NOT NULL, email TEXT, data TEXT NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY, login TEXT NOT NULL, kind TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at INTEGER NOT NULL, login TEXT NOT NULL, kind TEXT NOT NULL,
  rcpt TEXT NOT NULL, subject TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS log_login ON log (login, id);
CREATE TABLE IF NOT EXISTS languages (login TEXT PRIMARY KEY, lang TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS mails (id TEXT PRIMARY KEY, login TEXT NOT NULL, at INTEGER NOT NULL, pages BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS mails_at ON mails (at);
"""


class Store:
    def __init__(self, path=DB_PATH):
        self.path = path
        self._lock = threading.Lock()
        with self.db() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    def db(self):
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.execute("PRAGMA busy_timeout=15000")
        return _Closing(c)

    # global settings
    def config(self):
        with self.db() as c:
            row = c.execute("SELECT v FROM config WHERE k = 'config'").fetchone()
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        if row:
            saved = json.loads(row[0])
            for k in cfg:
                if k in saved:
                    cfg[k] = saved[k]
            for r in ROLES:
                cfg["allow"].setdefault(r, list(ROLE_KINDS[r]))
                cfg["allow"][r] = [k for k in cfg["allow"][r] if k in ROLE_KINDS[r]]
            # A kind added after the settings were saved starts out allowed for the roles it is meant for.
            for k in KINDS:
                if k not in saved.get("known", ["quota", "quarantine", "stats"]):
                    for r in ROLES:
                        if k in ROLE_KINDS[r] and k not in cfg["allow"][r]:
                            cfg["allow"][r].append(k)
            cfg["known"] = list(KINDS)
            for k in KINDS:
                cfg["defaults"][k] = {**DEFAULT_PREFS[k], **cfg["defaults"].get(k, {})}
        return cfg

    def set_config(self, cfg):
        with self.db() as c:
            c.execute("INSERT INTO config (k, v) VALUES ('config', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (json.dumps(cfg),))

    # personal preferences
    def prefs(self, login):
        with self.db() as c:
            row = c.execute("SELECT role, email, data, updated FROM prefs WHERE login = ?", (login,)).fetchone()
        if not row:
            return None
        return {"role": row[0], "email": row[1] or "", "data": json.loads(row[2]), "updated": row[3]}

    def all_prefs(self):
        with self.db() as c:
            rows = c.execute("SELECT login, role, email, data FROM prefs").fetchall()
        return {r[0]: {"role": r[1], "email": r[2] or "", "data": json.loads(r[3])} for r in rows}

    def set_prefs(self, login, role, email, data):
        with self.db() as c:
            c.execute("INSERT INTO prefs (login, role, email, data, updated) VALUES (?, ?, ?, ?, ?) ON CONFLICT(login) DO UPDATE SET "
                      "role = excluded.role, email = excluded.email, data = excluded.data, updated = excluded.updated",
                      (login, role, email, json.dumps(data), int(time.time())))

    # the language someone chose in Insights or in an email; None when they never did
    def language(self, login):
        with self.db() as c:
            row = c.execute("SELECT lang FROM languages WHERE login = ?", (login,)).fetchone()
        return row[0] if row else None

    def set_language(self, login, lang):
        with self.db() as c:
            c.execute("INSERT INTO languages (login, lang, at) VALUES (?, ?, ?) ON CONFLICT(login) DO UPDATE SET lang = excluded.lang, at = excluded.at",
                      (login, lang, int(time.time())))

    # sent emails in every language, for "Read this in ..."
    def keep_mail(self, mid, login, pages):
        with self.db() as c:
            c.execute("DELETE FROM mails WHERE at < ?", (int(time.time()) - MAIL_DAYS * 86400,))
            c.execute("INSERT INTO mails (id, login, at, pages) VALUES (?, ?, ?, ?)",
                      (mid, login, int(time.time()), zlib.compress(json.dumps(pages).encode(), 9)))

    def mail(self, mid):
        with self.db() as c:
            row = c.execute("SELECT login, at, pages FROM mails WHERE id = ? AND at >= ?", (mid, int(time.time()) - MAIL_DAYS * 86400)).fetchone()
        return {"login": row[0], "at": row[1], "pages": json.loads(zlib.decompress(row[2]))} if row else None

    # notifier bookkeeping
    def get(self, key, default=None):
        with self.db() as c:
            row = c.execute("SELECT v FROM state WHERE k = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        with self.db() as c:
            c.execute("INSERT INTO state (k, v, at) VALUES (?, ?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v, at = excluded.at",
                      (key, json.dumps(value), int(time.time())))

    def swap(self, key, old, new):
        """Changes a value only if it is still `old`, so that of two at the same time one wins."""
        with self.db() as c:
            return c.execute("UPDATE state SET v = ?, at = ? WHERE k = ? AND v = ?",
                             (json.dumps(new), int(time.time()), key, json.dumps(old))).rowcount == 1

    def log(self, login, kind, rcpt, subject, status, detail=""):
        with self.db() as c:
            c.execute("INSERT INTO log (at, login, kind, rcpt, subject, status, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                      (int(time.time()), login, kind, rcpt, subject[:300], status, detail[:500]))
            c.execute("DELETE FROM log WHERE id < (SELECT MAX(id) - 5000 FROM log)")

    def recent(self, login=None, limit=15):
        sql = "SELECT at, login, kind, rcpt, subject, status, detail FROM log"
        args = ()
        if login is not None:
            sql += " WHERE login = ?"
            args = (login,)
        with self.db() as c:
            rows = c.execute(sql + " ORDER BY id DESC LIMIT ?", args + (limit,)).fetchall()
        return [dict(zip(("at", "login", "kind", "rcpt", "subject", "status", "detail"), r)) for r in rows]

    def queue_test(self, login, kind):
        with self.db() as c:
            n = c.execute("SELECT COUNT(*) FROM log WHERE login = ? AND at > ? AND status LIKE 'test%'",
                          (login, int(time.time()) - 600)).fetchone()[0]
            n += c.execute("SELECT COUNT(*) FROM outbox WHERE login = ?", (login,)).fetchone()[0]
            if n >= 6:
                return False
            c.execute("INSERT INTO outbox (login, kind, created) VALUES (?, ?, ?)", (login, kind, int(time.time())))
        return True

    def take_tests(self):
        with self.db() as c:
            rows = c.execute("SELECT id, login, kind, created FROM outbox ORDER BY id LIMIT 20").fetchall()
            if rows:
                c.execute(f"DELETE FROM outbox WHERE id IN ({','.join('?' * len(rows))})", [r[0] for r in rows])
        return rows


class _Closing:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *exc):
        self.conn.close()


# ---------------------------------------------------------------- mailcow data

_files = {}


def _load(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    hit = _files.get(path)
    if hit and hit[0] == st.st_mtime:
        return hit[1]
    with open(path) as f:
        data = json.load(f)
    _files[path] = (st.st_mtime, data)
    return data


def directory():
    return _load(DIRECTORY_FILE) or {"generated": 0, "hostname": "", "domains": [], "mailboxes": [], "admins": [], "domain_admins": {}}


def quarantine():
    return (_load(QUARANTINE_FILE) or {"items": []})["items"]


VERSION_TAG = re.compile(r"20\d\d-\d\d[a-z]?")
VERSIONS_FRESH = 3 * 86400  # asked once a day; older than this and nobody is told that all is up to date


def own_version(v, now):
    latest = str(v.get("latest") or "")
    if not re.fullmatch(r"\d\d\.\d\d\.\d{1,4}", latest):
        return None
    return latest if v.get("newer") else "" if now - (v.get("checked") or 0) < VERSIONS_FRESH else None


def versions(now=None):
    """The installed and the newest mailcow, from the health checks (collector/versions.py): {"installed", "latest", "behind",
    "security", "url", "found", "fresh"}. Without "latest" they could not be compared. "insights" is the version of a newer
    Insights, "" when this is the newest, and None when that is not known."""
    v = _load(VERSIONS_FILE) or {}
    m = v.get("mailcow") or {}
    out = {"installed": str(m.get("installed") or ""), "behind": int(m.get("behind") or 0), "security": bool(m.get("security")),
           "found": (v.get("found") or {}).get("at") or 0, "insights": own_version(v.get("insights") or {}, now or time.time()),
           "fresh": (now or time.time()) - (v.get("checked") or 0) < VERSIONS_FRESH}
    if VERSION_TAG.fullmatch(str(m.get("latest") or "")):
        out.update(latest=m["latest"], url=f"https://github.com/mailcow/mailcow-dockerized/releases/tag/{m['latest']}")
    return out


def identity(login, d=None):
    """(role, domains) of a mailcow login as of the latest export, or None if it can no longer sign in.
    domains is None for administrators (everything)."""
    d = d or directory()
    for a in d["admins"]:
        if a["username"] == login:
            if not a["active"]:
                return None
            if a["superadmin"]:
                return "admin", None
            doms = d["domain_admins"].get(login) or []
            return ("domainadmin", doms) if doms else None
    for m in d["mailboxes"]:
        if m["username"] == login:
            return ("user", [m["domain"]]) if m["active"] else None
    return None


# ---------------------------------------------------------------- quarantine links (no sign-in)
# Like mailcow's own release/delete links, the quarantine button in an email works without signing in: it carries a
# signed token for the recipient's login. Mailboxes only: administrators sign in, as theirs would open everybody's mail.
# The token only opens the quarantine manager (nothing else in Insights), and
# the login's role and domains are looked up again on every use, so someone who loses access loses the link too.
LINK_DAYS = 30


_link_store = None


def _store():
    global _link_store
    _link_store = _link_store or Store()
    return _link_store


def _link_secret(store=None):
    store = store or _store()
    secret = store.get("link:secret")
    if not secret:
        secret = secrets.token_hex(32)
        store.put("link:secret", secret)
        secret = store.get("link:secret") or secret  # another process may have won the race
    return secret.encode()


def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def link_token(login, now=None, store=None):
    exp = int((now or time.time()) + LINK_DAYS * 86400)
    body = f"{_b64(login.encode())}.{exp:x}"
    sig = _b64(hmac.new(_link_secret(store), b"quarantine:" + body.encode(), hashlib.sha256).digest()[:24])
    return f"{body}.{sig}"


def link_login(token, store=None):
    """(login, expires) for a valid, unexpired token, else None."""
    try:
        login64, exp, sig = token.split(".")
        good = _b64(hmac.new(_link_secret(store), b"quarantine:" + f"{login64}.{exp}".encode(), hashlib.sha256).digest()[:24])
        if not hmac.compare_digest(sig, good) or int(exp, 16) < time.time():
            return None
        return base64.urlsafe_b64decode(login64 + "=" * (-len(login64) % 4)).decode(), int(exp, 16)
    except (ValueError, UnicodeDecodeError):
        return None


def mailbox(login, d=None):
    for m in (d or directory())["mailboxes"]:
        if m["username"] == login:
            return m
    return None


QHASH_RE = re.compile(r"[a-f0-9]{64}")
FLAG_NAMES = Words({"virus": "virus found", "phishing": "phishing", "attachment": "dangerous attachment"})


def spam_levels(rcpt, d=None):
    """(junk, held) scores for a mailbox: its own spam filter setting in mailcow, else the server's."""
    d = d or directory()
    base = d.get("spam_defaults") or {"low": 8.0, "high": 15.0}
    own = next((m.get("spam") for m in d["mailboxes"] if m["username"] == (rcpt or "").lower()), None) or {}
    return float(own.get("low", base["low"])), float(own.get("high", base["high"]))


def danger(it, levels):
    """mailcow shows High for a virus; Insights adds phishing and dangerous attachments, and grades the rest by score."""
    flags = it.get("flags") or []
    if flags:
        return "High", cap(", ".join(FLAG_NAMES.get(f, f) for f in flags))
    if float(it.get("score") or 0) >= levels[1]:
        return "Medium", tr("Spam score above the level where mail is held")
    return "Low", tr("Likely spam, nothing dangerous found")


def in_scope(role, login, domains, address):
    address = (address or "").lower()
    if role == "user":
        return address == login
    if role == "domainadmin":
        return address.rsplit("@", 1)[-1] in domains
    return True


def default_from(d=None):
    d = d or directory()
    names = [x["domain"] for x in d["domains"] if x["active"]]
    host = (d.get("hostname") or "").lower()
    parent = host.split(".", 1)[1] if host.count(".") >= 2 else host
    if parent in names:
        return f"postmaster@{parent}"
    return f"postmaster@{names[0]}" if names else ""


def sender(cfg):
    return cfg.get("from") or default_from()


def tz(cfg):
    try:
        return ZoneInfo(cfg.get("tz") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


# ---------------------------------------------------------------- preferences

def effective(login, role, cfg, saved):
    """The kinds this login gets and their options: saved choices, else the mailbox defaults."""
    allowed = cfg["allow"].get(role, [])
    if saved:
        data = saved["data"]
    elif role == "user":
        data = cfg["defaults"]
    else:
        data = {}
    out = {}
    for k in KINDS:
        p = {**DEFAULT_PREFS[k], **(data.get(k) or {})}
        p["on"] = bool(p.get("on")) and k in allowed and k in ROLE_KINDS[role]
        out[k] = p
    return out


def recipient(login, role, saved):
    if role == "user":
        return login
    return (saved or {}).get("email") or ""


def clean_kind(kind, raw, base=None):
    """Validates one kind's options; unknown values fall back to the current or default ones."""
    p = dict(base or DEFAULT_PREFS[kind])
    if kind == "cleanup":
        return p
    raw = raw if isinstance(raw, dict) else {}
    if "on" in raw:
        p["on"] = bool(raw["on"])
    if kind == "quota" and raw.get("threshold") in THRESHOLDS:
        p["threshold"] = raw["threshold"]
    if kind == "quarantine":
        if raw.get("every") in QUARANTINE_EVERY:
            p["every"] = raw["every"]
        if raw.get("what") in QUARANTINE_WHAT:
            p["what"] = raw["what"]
    if kind == "stats" and raw.get("every") in STATS_EVERY:
        p["every"] = raw["every"]
    if kind == "alerts" and raw.get("level") in ALERT_LEVELS:
        p["level"] = raw["level"]
    return p


def clean_prefs(raw, current):
    raw = raw if isinstance(raw, dict) else {}
    return {k: clean_kind(k, raw.get(k), current.get(k)) for k in KINDS}


def clean_config(raw, current):
    cfg = json.loads(json.dumps(current))
    raw = raw if isinstance(raw, dict) else {}
    d = directory()
    if "from" in raw:
        addr = str(raw["from"] or "").strip().lower()
        if addr and (not EMAIL_RE.match(addr) or addr.rsplit("@", 1)[1] not in {x["domain"] for x in d["domains"]}):
            raise ValueError(tr("The sender must be an address in one of this server's domains."))
        cfg["from"] = addr
    if "from_name" in raw:
        name = re.sub(r"[\r\n\"<>]", "", str(raw["from_name"] or "")).strip()[:60]
        cfg["from_name"] = name or "Insights"
    if "tz" in raw:
        try:
            ZoneInfo(str(raw["tz"]))
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(tr("Unknown time zone."))
        cfg["tz"] = str(raw["tz"])
    if "lang" in raw:
        if raw["lang"] not in i18n.LANGS:
            raise ValueError(tr("Unknown language."))
        cfg["lang"] = raw["lang"]
    if "hour" in raw:
        if not isinstance(raw["hour"], int) or not 0 <= raw["hour"] <= 23:
            raise ValueError(tr("The hour must be between 0 and 23."))
        cfg["hour"] = raw["hour"]
    if isinstance(raw.get("allow"), dict):
        for r in ROLES:
            if isinstance(raw["allow"].get(r), list):
                cfg["allow"][r] = [k for k in ROLE_KINDS[r] if k in raw["allow"][r]]
    if isinstance(raw.get("defaults"), dict):
        for k in KINDS:
            if k in raw["defaults"]:
                cfg["defaults"][k] = clean_kind(k, raw["defaults"][k], cfg["defaults"][k])
    return cfg


def timezones():
    try:
        import zoneinfo
        zones = sorted(z for z in zoneinfo.available_timezones() if "/" in z and not z.startswith(("Etc/", "SystemV/", "posix/", "right/")))
        return zones or ["UTC"]
    except Exception:
        return ["UTC", "Europe/Copenhagen"]


# ---------------------------------------------------------------- context

class Ctx:
    def __init__(self, login, role, domains, cfg, prefs, email, now=None):
        self.login, self.role, self.domains = login, role, domains
        self.cfg, self.prefs, self.email = cfg, prefs, email
        self.dir = directory()
        self.tz = tz(cfg)
        self.now = now or time.time()
        self.base = "https://" + (self.dir.get("hostname") or "localhost")
        self.read_in = None     # lang -> address of the same email in that language
        self.tips = {}  # {account suggestion: when it was last emailed}, set by the notifier

    @property
    def site(self):
        """MAILCOW_HOSTNAME, the name users know the server by."""
        return self.dir.get("hostname") or tr("the mail server")

    def scope(self, domain=None):
        return S.Scope({"X-Insights-User": self.login, "X-Insights-Role": self.role,
                        "X-Insights-Domains": ",".join(self.domains or [])}, domain)

    def mailboxes(self):
        return [m for m in self.dir["mailboxes"] if m["active"] and in_scope(self.role, self.login, self.domains, m["username"])]

    def local(self, ts):
        return datetime.fromtimestamp(ts, self.tz)

    def when(self, ts):
        t = self.local(ts)
        return f"{weekday(t, short=True)} {day_month(t)} {t:%H:%M}"

    def home(self):
        return {"admin": "/admin/mailbox", "domainadmin": "/domainadmin/mailbox", "user": "/user"}[self.role]

    def audience(self):
        if self.role == "user":
            return self.login
        if self.role == "domainadmin":
            return ", ".join(self.domains) if len(self.domains) <= 3 else many(len(self.domains), "domain")
        return self.dir.get("hostname") or tr("this server")


def slot(every, cfg, now):
    """(key, start time) of the current delivery slot: hourly, daily, weekly (Sunday) or monthly (the 1st)."""
    t = datetime.fromtimestamp(now, tz(cfg))
    if every == "hourly":
        return t.strftime("%Y-%m-%dT%H"), t.replace(minute=0, second=0, microsecond=0).timestamp()
    anchor = t.replace(hour=cfg.get("hour", 7), minute=0, second=0, microsecond=0)
    if every == "daily":
        if t < anchor:
            anchor -= timedelta(days=1)
    elif every == "weekly":
        anchor -= timedelta(days=(t.weekday() + 1) % 7)  # Sunday
        if t < anchor:
            anchor -= timedelta(days=7)
    elif every == "monthly":
        anchor = anchor.replace(day=1)
        if t < anchor:
            anchor = (anchor - timedelta(days=1)).replace(day=1)
    return anchor.strftime("%Y-%m-%d"), anchor.timestamp()


def next_slot(every, cfg, now=None):
    """When the next weekly or monthly slot starts."""
    start = datetime.fromtimestamp(slot(every, cfg, now or time.time())[1], tz(cfg))
    return int((start + timedelta(days=7) if every == "weekly" else (start + timedelta(days=32)).replace(day=1)).timestamp())


class Period:
    """A [start, end) time range usable with the server's logs_* helpers."""

    def __init__(self, start, end, name, label=None):
        self.start, self.end, self.name, self._label = int(start), int(end), name, label
        self.filter = f"_time:[{S.fmt(self.start)}, {S.fmt(self.end)})"

    @property
    def label(self):
        """The period in words, in the language in use."""
        return self._label() if self._label else ""

    def previous(self):
        span = self.end - self.start
        return Period(self.start - span, self.start, self.name)


def last_period(every, tzinfo, now=None):
    """The most recent complete week (Sunday to Saturday, so the report can go out on Sunday morning) or calendar
    month, in local time."""
    t = datetime.fromtimestamp(now or time.time(), tzinfo)
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
    if every == "weekly":
        end = midnight - timedelta(days=(t.weekday() + 1) % 7)  # the latest Sunday 00:00
        start = end - timedelta(days=7)
        last = end - timedelta(days=1)

        def label():
            dot = "" if i18n.current() == "en" else "."
            return (f"{day_month(start)} – {day_month(last)} {last.year}" if start.month != last.month else
                    f"{start.day}{dot}–{day_month(last)} {last.year}")
        # Named by its first day; differs from the old Monday-based ISO week names, so no week is mistaken for sent.
        p = Period(start.timestamp(), end.timestamp(), f"week-{start:%Y-%m-%d}", label)
        p.every = "weekly"
        p.prev_label = mark("the week before")
        return p
    end = midnight.replace(day=1)
    start = (end - timedelta(days=1)).replace(day=1)
    p = Period(start.timestamp(), end.timestamp(), f"{start.year}-{start.month:02d}", lambda: f"{month(start)} {start.year}")
    p.every = "monthly"
    p.month = lambda: month(start)
    # The month before is a different length; compare with it as it was.
    prev_start = (start - timedelta(days=1)).replace(day=1)
    p.previous = lambda: Period(prev_start.timestamp(), start.timestamp(), "")
    p.prev_label = mark("the month before")
    return p


# ---------------------------------------------------------------- formatting

DOMAINISH = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.[A-Za-z]{2,}\b")


def defang(text):
    """example.com -> example·com (middle dot). Spam senders and subjects quoted in an email would otherwise be
    looked up as links by spam filters (ours included), and their blocklisted domains would mark the notification as
    spam. Rspamd reads "[.]" and "․" (one-dot leader) as dots and scores them as obfuscation; a middle dot it leaves alone."""
    return DOMAINISH.sub(lambda m: m.group(0).replace(".", "\u00b7"), str(text or ""))


def defang_remote(text, ctx):
    """defang(), but this server's own domains and hostname stay readable (they are not on any blocklist)."""
    own = {d["domain"] for d in ctx.dir.get("domains", [])} | {ctx.dir.get("hostname") or ""}

    def fix(m):
        name = m.group(0).lower().lstrip("@")
        return m.group(0) if any(name == o or name.endswith("." + o) for o in own if o) else m.group(0).replace(".", "\u00b7")
    return DOMAINISH.sub(fix, str(text or ""))


def change(now, before):
    if not before:
        return "" if not now else tr("new")
    by = 100 * (now - before) / before
    if abs(by) < 1:
        return tr("about the same")
    return f"{'▲' if by > 0 else '▼'} {pct(abs(by))}"


AHEAD = 120   # days; a mailbox that is full within this time at its current pace is worth a word


def soon(days):
    """When a mailbox is full at its current pace, or "" when that is too far away to mean anything."""
    if days is None or days >= AHEAD:
        return ""
    return advice.span(0) if days < 1 else tr("about {span}", span=advice.span(days * 86400))


PILL = {"critical": ("Now", "critical"), "warning": ("Soon", "warning"), "info": ("Tip", "accent")}
TIP_DAYS = 27   # the same reminder about account safety comes at most once a month, also in weekly reports


def page(ctx, where):
    """Address of a page in Insights; `where` is a view, with the choices to make on it."""
    return f"{ctx.base}/insights/#view={where}"


def advice_rows(ctx, items):
    """attention() as email rows: what it is, why it matters, and one link."""
    rows = []
    for it in items:
        text, tone = PILL[it["level"]]
        rows.append({"pill": tr(text), "tone": tone, "title": defang_remote(it["title"], ctx), "detail": defang_remote(it["detail"], ctx),
                     "link": (it["action"], (it["url"] if it["url"].startswith("https://") else ctx.base + it["url"]) if it.get("url") else page(ctx, it.get("link") or it["view"]))})
    return rows


def look_count(k):
    return tr("{thing} to look at", thing=many(k, 'thing'))


# ---------------------------------------------------------------- quota

def quota_levels(threshold):
    return sorted({threshold} | {x for x in (95, 100) if x > threshold})


def quota_level(pct, levels):
    return max([x for x in levels if pct >= x], default=0)


def quota_growth(boxes):
    """Bytes per day each mailbox grows, from the five-minute samples: the slower of its pace over two weeks and over a
    month, so one large message or a single busy week does not predict a full mailbox."""
    out = {}
    for chunk in range(0, len(boxes), 40):
        sel = 'mailbox=~' + S.q("(?i)(" + "|".join(S.rx(b) for b in boxes[chunk:chunk + 40]) + ")")
        for days in (14, 30):
            try:
                for m, v in S.prom_vector(f"deriv(mailcow_mailbox_used_bytes{{{sel}}}[{days}d])"):
                    box = m.get("mailbox", "").lower()
                    out[box] = min(out.get(box, v * 86400), v * 86400)
            except Exception as e:
                print(f"growth over {days} days: {e}", flush=True)
                return {}  # half an answer would look like a faster pace
    return out


def full_in(m, pace):
    """Days until a mailbox is full at this pace, or None when it does not grow, has no limit or is full already."""
    g = pace.get(m["username"])
    return (m["quota"] - m["used"]) / g if g and g > 0 and m["used"] < m["quota"] else None


HISTORY_DAYS = 90
GRAPHS = 8    # mailboxes with a graph in one email; mail programs cut off messages over about 100 KB


def quota_history(boxes, days=HISTORY_DAYS):
    """How full each mailbox was at the end of each day, oldest first: {mailbox: [percent or None, ...]}."""
    if not boxes:
        return {}
    end = int(time.time() // 3600 * 3600)
    sel = 'mailbox=~' + S.q("(?i)(" + "|".join(S.rx(b) for b in boxes) + ")")
    query = (f"100 * max by (mailbox) (last_over_time(mailcow_mailbox_used_bytes{{{sel}}}[1d])) / "
             f"(max by (mailbox) (last_over_time(mailcow_mailbox_quota_bytes{{{sel}}}[1d])) > 0)")
    try:
        res = S.http_json(f"{S.VM}/api/v1/query_range", {"query": query, "start": end - (days - 1) * 86400, "end": end, "step": 86400})
    except Exception as e:
        print(f"quota history: {e}", flush=True)
        return {}
    out = {}
    for x in res.get("data", {}).get("result", []):
        vals = [None] * days
        for ts, v in x.get("values", []):
            # VictoriaMetrics may align samples half a day off; whole days counted back from the end keep them apart
            i = days - 1 - int((end - float(ts)) // 86400)
            if 0 <= i < days:
                vals[i] = float(v)
        out[x["metric"].get("mailbox", "").lower()] = vals
    return out


def quota_graph(ctx, r, history, pace):
    """The way a mailbox got here and, when it grows, where it is heading; None without at least a week of history."""
    past = history.get(r["mailbox"]) or []
    while past and past[0] is None:
        past = past[1:]
    if len(past) < 7:
        return None
    for i, v in enumerate(past):    # a day without samples keeps the level of the day before
        if v is None:
            past[i] = past[i - 1]
    past[-1] = r["pct"]
    days = full_in({**r, "username": r["mailbox"]}, pace)
    ahead, note, when = [], "", ""
    if r["pct"] >= 99.95:
        pass        # the text beside the graph says that it is full
    elif days is None:
        note = tr("It is not growing at the moment, so there is no date to expect.") if r["mailbox"] in pace else ""
    else:
        crosses = days < AHEAD
        rate = (100 - r["pct"]) / days
        span = max(1, math.ceil(days)) if crosses else 45
        ahead = [min(100, r["pct"] + rate * d) for d in range(1, span + 1)]
        if crosses:
            t = datetime.fromtimestamp(ctx.now + days * 86400, ctx.tz)
            when = day_month(t)
            note = tr("Dotted: at the current pace it is full around {when}.", when=when)
        else:
            note = tr("Dotted: at the current pace it is not full within the next 4 months.")
    first = datetime.fromtimestamp(ctx.now - (len(past) - 1) * 86400, ctx.tz)
    return {"past": past, "ahead": ahead, "from": day_month(first), "when": when, "note": note}


def quota_rows(ctx):
    rows = []
    for m in ctx.mailboxes():
        if m["quota"] > 0:
            rows.append({"mailbox": m["username"], "name": m["name"], "used": m["used"], "quota": m["quota"],
                         "messages": m["messages"], "pct": 100 * m["used"] / m["quota"]})
    rows.sort(key=lambda r: -r["pct"])
    return rows


MAILBOX_SUMMARIES = "/data/mailbox"   # written by the host's mailcow-insights-mailbox (Clean up)


def storage_summary(login):
    key = hashlib.sha256(login.encode()).hexdigest()[:32]
    try:
        with open(f"{MAILBOX_SUMMARIES}/{key}.json") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


KIND_FOLDERS = Words({"inbox": "Inbox", "archive": "Archive", "other": "Other folders", "sent": "Sent", "drafts": "Drafts", "trash": "Trash", "junk": "Junk"})


def way_rows(ctx, ways):
    return [{"title": w["title"], "detail": w["detail"], "value": size(w["bytes"]), "link": (w["action"], page(ctx, w["link"]))} for w in ways]


def fill_bars(summary):
    """What is in the mailbox: by kind of folder, and the sorted mail by category."""
    kinds, cats = {}, {}
    for f in summary.get("folders", []):
        kinds[f["kind"]] = kinds.get(f["kind"], 0) + f["bytes"]
    for f in summary.get("explore", {}).get("folders", {}).values():
        for c, v in (f.get("parts") or {}).items():
            cats[c] = cats.get(c, 0) + v[1]
    by_kind = sorted(((KIND_FOLDERS.get(k, k.capitalize()), v) for k, v in kinds.items() if v >= advice.MIB), key=lambda x: -x[1])
    by_cat = sorted(((name, cats.get(c, 0)) for c, name in advice.CATEGORIES if cats.get(c, 0) >= advice.MIB), key=lambda x: -x[1])
    return [b for b in ({"type": "bars", "title": tr("What fills it"), "items": by_kind},
                        {"type": "bars", "title": tr("By category, without Sent, Trash and Junk"), "items": by_cat}) if b["items"]]


def quota_detail(r, room, graph=None):
    """One mailbox for an administrator: sizes only, never what is in it. A graph already gives the date it is full."""
    full = tr(" and is refusing mail now") if r["pct"] >= 99.95 else tr(", full in {full_in}", full_in=r['full_in']) if r["full_in"] and not graph else ""
    out = [tr("{used} of {quota}", used=size(r['used']), quota=size(r['quota'])) + full]
    if not room["free"]:
        return out
    if room["free"] < 0.05 * r["quota"]:
        return out + [tr("Little to clean up: it needs a larger quota")]
    top = room["ways"][0]
    mostly = {"trash": tr("Trash"), "junk": tr("Junk"), "promotions": tr("old promotions"), "updates": tr("old updates"), "social": tr("old social mail")}[top["key"]] if top["bytes"] > room["free"] / 2 else ""
    return out + [tr("About {room} can be cleaned up{mostly}", room=size(room['free']), mostly=tr(", mostly {mostly}", mostly=mostly) if mostly else "")]


def build_quota(ctx, newly=None, preview=False):
    """newly: mailboxes that just crossed a level (scheduled sends). Returns None when there is nothing to say."""
    threshold = ctx.prefs["quota"]["threshold"]
    rows = quota_rows(ctx)
    over = [r for r in rows if r["pct"] >= threshold]
    if newly is not None:
        newly = [r for r in rows if r["mailbox"] in newly]
        if not newly:
            return None
    sample = False
    if newly is None:
        newly = over
        if not newly and preview:
            newly, sample = rows[:3] if ctx.role != "user" else rows[:1], True
        if not newly:
            return None
    pace = quota_growth([r["mailbox"] for r in (over or newly)][:200])
    for r in rows:
        r["full_in"] = soon(full_in({**r, "username": r["mailbox"]}, pace))

    shown = [r["mailbox"] for r in newly + [x for x in over if x not in newly]][:GRAPHS]
    history = quota_history(shown)
    graphs = {r["mailbox"]: quota_graph(ctx, r, history, pace) for r in rows if r["mailbox"] in shown}

    blocks = []
    if sample:
        blocks.append({"type": "note", "text": tr("Preview: nothing is above {threshold}% right now, so this shows the "
                                                  "{fullest}.", threshold=threshold, fullest=tr("fullest mailboxes") if ctx.role != 'user' else tr("mailbox as it is"))})
    levels = [pct(x) for x in quota_levels(threshold)]
    if ctx.role == "user":
        r = newly[0]
        summary = storage_summary(r["mailbox"])
        room = advice.room(summary)
        graph = graphs.get(r["mailbox"])
        title = tr("Your mailbox is {value}% full", value=fnum(r['pct'], ".0f"))
        if room["free"] >= 0.01 * r["quota"]:
            title += tr(". You can free about {size}", size=size(room["free"]))
        if r["pct"] >= 99.95:
            then = tr("New mail is being refused, and senders get it back as undeliverable.")
        else:
            then = (tr("At the current pace it is full in {full_in}, and then new mail is refused.", full_in=r['full_in']) if r["full_in"] and not graph
                    else tr("When it is full, new mail is refused."))
        intro = tr("{used} of {quota} used. {then}", used=size(r['used']), quota=size(r['quota']), then=then)
        blocks.append({"type": "graph", **graph} if graph else {"type": "meter", "pct": r["pct"]})
        if room["ways"] or room["look"]:
            after = max(0, 100 * (r["used"] - room["free"]) / r["quota"])
            blocks.append({"type": "rows", "title": tr("Quickest ways to make room"), "items": way_rows(ctx, room["ways"] + room["look"])})
            if room["free"]:
                what = tr("Doing this") if len(room["ways"]) == 1 else tr("The first {room}", room=len(room['ways']))
                blocks.append({"type": "text", "text": tr("{what} would bring you down to {after}%. Mail you move to Trash "
                                                          "frees space once Trash is emptied.", what=what, after=fnum(after, ".0f"))})
        blocks += fill_bars(summary) if summary else []
        button = {"label": tr("Open Clean up"), "url": page(ctx, "clean")}
        foot = (tr("The links open the right messages in Insights, after you sign in with your email address and webmail "
                   "password. Nothing is deleted until you confirm it there. You get this email at {levels}; the mail report "
                   "tells you when it will fill up within a few months.", levels=listing(levels)))
    else:
        count = len(newly)
        title = (tr("{newly} is {newly2}% full", newly=newly[0]['mailbox'], newly2=fnum(newly[0]['pct'], ".0f")) if count == 1
                 else tr("{count} mailboxes are nearly full", count=count))
        intro = tr("In {audience}. A full mailbox refuses new mail, and senders get it back as undeliverable.", audience=ctx.audience())

        def entries(items):
            return [{"title": r["mailbox"], "lines": quota_detail(r, advice.room(storage_summary(r["mailbox"])), graphs.get(r["mailbox"])),
                     "badge": pct(r["pct"]), "tone": "critical" if r["pct"] >= 95 else "warning",
                     "graph": graphs.get(r["mailbox"])} for r in items]
        blocks.append({"type": "rows", "title": tr("Just passed the limit") if not sample else tr("Fullest mailboxes"), "items": entries(newly[:40])})
        rest = [r for r in over if r not in newly]
        if rest:
            blocks.append({"type": "rows", "title": tr("Also above {threshold}%", threshold=threshold), "items": entries(rest[:30])})
        button = {"label": tr("Open Mailboxes"), "url": page(ctx, "mailboxes")}
        foot = (tr("You only see sizes, never what is in a mailbox. Owners find the same clean-up suggestions on the Storage "
                   "and cleanup page when they sign in to Insights themselves. Quotas are changed on {site} under Mailboxes.", site=ctx.site))
    return {"kind": "quota", "subject": title, "title": title, "intro": intro, "blocks": blocks, "button": button, "foot": foot}


# ---------------------------------------------------------------- quarantine

def quarantine_window(every):
    return {"instant": 3600, "hourly": 3600, "daily": 86400, "weekly": 7 * 86400}[every]


def quarantine_items(ctx, after_id=None, since=None):
    what = ctx.prefs["quarantine"]["what"]
    out = []
    for it in quarantine():
        if after_id is not None and it["id"] <= after_id:
            continue
        if since is not None and it["created"] < since:
            continue
        if what == "held" and it["action"] != "reject":
            continue
        if in_scope(ctx.role, ctx.login, ctx.domains, it["rcpt"]):
            out.append(it)
    return out


def held_groups(ctx, items, most, with_boxes=False):
    """Repeated spam as one row each: what it says, how often, and whether it is dangerous."""
    groups = sorted(advice.campaigns(items), key=lambda c: -len(c["items"])) if not with_boxes else advice.campaigns(items)
    rows = []
    for c in groups[:most]:
        flags = sorted({f for it in c["items"] for f in it.get("flags") or []})
        k = len(c["items"])
        rows.append({"title": defang((c["subject"] or tr("(no subject)"))[:90]),
                     "detail": tr("{messages} to {mailboxes}", messages=many(k, "message"), mailboxes=many(c["mailboxes"], "mailbox", "mailboxes")) if with_boxes else
                               "" if k > 1 else defang(c["items"][0]["sender"]),
                     "badge": cap(", ".join(FLAG_NAMES.get(f, f) for f in flags)) if flags else "" if with_boxes or k == 1 else many(k, "time"),
                     "tone": "critical" if flags else "muted"})
        if flags and k > 1 and not with_boxes:
            rows[-1]["detail"] = many(k, "time")
    left = groups[most:]
    if left and not with_boxes:
        rows.append({"title": many(sum(len(c["items"]) for c in left), "other"), "detail": ""})
    return rows


def build_quarantine(ctx, items, preview=False):
    sample = False
    if not items and preview:
        items = quarantine_items(ctx, since=ctx.now - 7 * 86400)
        sample = True
    if not items:
        return None
    items = sorted(items, key=lambda it: -it["created"])
    held = [it for it in items if it["action"] == "reject"]
    junk = [it for it in items if it["action"] != "reject"]
    scope = [it for it in quarantine() if in_scope(ctx.role, ctx.login, ctx.domains, it["rcpt"])]
    why = advice.review(scope, lambda a: spam_levels(a, ctx.dir), quarantine())
    look = [it for it in held if why.get(it["id"])]
    spam = [it for it in held if not why.get(it["id"])]
    every = ctx.prefs["quarantine"]["every"]
    since = {"instant": tr("Held just now"), "hourly": tr("Held in the last hour"), "daily": tr("Held since yesterday"),
             "weekly": tr("Held this week")}[every] if not sample else tr("Held in the last 7 days")
    # Only a mailbox gets links that work without signing in. An administrator's would open the mail of many people.
    own = ctx.role == "user"
    manager = ctx.base + "/insights/q/" + link_token(ctx.login) if own else ""
    blocks = []
    if sample:
        blocks.append({"type": "note", "text": tr("Preview: shows messages from the last 7 days, whether or not they were in "
                                                  "an earlier summary.")})

    if not held:
        title = tr("{junk} went to Junk", junk=many(len(junk), 'message'))
    elif not look:
        title = f"{many(len(held), 'held message')}, " + (tr("almost certainly spam") if len(held) == 1 else tr("none worth a look"))
    elif len(held) == 1:
        title = tr("1 held message is worth a look")
    else:
        title = (tr("1 of {held} held messages is worth a look", held=n(len(held))) if len(look) == 1 else
                 tr("{look} of {held} held messages are worth a look", look=n(len(look)), held=n(len(held))))

    def entry(it, with_to):
        return {"title": defang((it["subject"] or tr("(no subject)"))[:90]),
                "lines": [f"{defang(it['sender'])}, {ctx.when(it['created'])}"] + ([tr("To {rcpt}", rcpt=it['rcpt'])] if with_to else []) + [why[it["id"]]],
                "link": (tr("Preview"), f"{manager or ctx.base + '/insights'}/message/{it['qhash']}") if QHASH_RE.fullmatch(it.get("qhash") or "") else None}

    def looks(some, most, heading, with_to):
        blocks.append({"type": "rows", "title": heading, "items": [entry(it, with_to) for it in some[:most]]})
        if len(some) > most:
            blocks.append({"type": "text", "text": tr("And {some} more, marked in the quarantine manager.", some=len(some) - most)})
    if ctx.role == "user":
        rest = tr("The rest are almost certainly spam, so you can ignore them.") if look and spam else \
               tr("You can ignore them: held mail is removed by itself.") if held and not look else ""
        intro = tr("{since} for {login}. {rest}", since=since, login=ctx.login, rest=rest).strip()
        if look:
            looks(look, 10, tr("Worth a look"), False)
            blocks.append({"type": "text", "text": tr("Preview first. Release a message only if you know the sender and "
                                                      "expected it.")})
        if spam:
            blocks.append({"type": "rows", "title": tr("Almost certainly spam ({spam})", spam=n(len(spam))), "items": held_groups(ctx, spam, 5)})
        # What is still waiting from earlier summaries, kept apart from what is new.
        new = {it["id"] for it in items}
        older = sorted((it for it in scope if it["action"] == "reject" and it["id"] not in new), key=lambda it: -it["created"])
        if older:
            worth = [it for it in older if why.get(it["id"])]
            heading = tr("Still waiting from before ({older})", older=n(len(older)))
            if worth:
                looks(worth, 3, heading, False)
                if len(older) > len(worth):
                    blocks.append({"type": "text", "text": tr("The other one is almost certainly spam.") if len(older) - len(worth) == 1 else
                                   tr("The other {older} are almost certainly spam.", older=n(len(older) - len(worth)))})
            else:
                blocks.append({"type": "text", "title": heading, "text": tr("None of them looks worth your time.")})
        if junk:
            blocks.append({"type": "rows", "title": tr("Delivered to your Junk folder ({junk})", junk=n(len(junk))), "items": held_groups(ctx, junk, 5)})
    else:
        boxes = len({it["rcpt"] for it in items})
        intro = tr("{since}, {mailboxes} in {audience}.", since=since, mailboxes=many(boxes, "mailbox", "mailboxes"), audience=ctx.audience())
        wide = [c for c in advice.campaigns(spam) if c["mailboxes"] >= 2 and len(c["items"]) >= 3]
        if wide:
            blocks.append({"type": "rows", "title": tr("Campaigns that hit several mailboxes"),
                           "items": held_groups(ctx, [it for c in wide for it in c["items"]], 5, with_boxes=True)})
        per = {}
        for it in items:
            p = per.setdefault(it["rcpt"], [0, 0, 0])
            p[0 if it["action"] == "reject" else 1] += 1
            p[2] += bool(why.get(it["id"]))
        ranked = sorted(per.items(), key=lambda kv: (-kv[1][2], -kv[1][0], -kv[1][1]))
        blocks.append({"type": "rows", "title": tr("Per mailbox"), "items": [
            {"title": k, "detail": ", ".join([tr("{number} held", number=n(h))] * bool(h) + [tr("{number} to Junk", number=n(j))] * bool(j)),
             "badge": tr("{w} worth a look", w=n(w)) if w else "", "tone": "warning"} for k, (h, j, w) in ranked[:25]]})
        if len(ranked) > 25:
            blocks.append({"type": "text", "text": tr("And {ranked} more mailboxes.", ranked=len(ranked) - 25)})
        if look:
            looks(look, 8, tr("Worth a look"), True)
    return {"kind": "quarantine", "subject": title, "title": title, "intro": intro, "blocks": blocks,
            "button": {"label": tr("Open the quarantine manager"), "url": manager or page(ctx, "spam&tab=held")},
            "foot": tr("There you can preview a message safely, release it, delete it or learn it as spam. The links work "
                       "without signing in for {link_days} days, so do not forward this email.", link_days=LINK_DAYS) if own else
            tr("There you can preview a message safely, release it, delete it or learn it as spam. The links ask you to sign in.")}


# ---------------------------------------------------------------- alerts

def alerts_for(ctx, found):
    level = ctx.prefs["alerts"]["level"]
    return [a for a in found if alerts.in_scope(a, ctx.role, ctx.domains) and (level == "all" or a["severity"] == "critical" or a.get("always"))]


def protection(ctx, alert):
    """How the mailbox in an alert is protected, which decides how urgent it is."""
    box = alert["key"].split(":")[1] if alert["kind"] in ("compromise", "target") and ":" in alert["key"] else ""
    a = (mailbox(box, ctx.dir) or {}).get("account") or {}
    if not a.get("local"):
        return []
    has = listing([t for t, on in ((tr("two-factor login"), a.get("tfa")), (tr("a passkey"), a.get("passkey"))) if on])
    return [[tr("Protection"), " ".join([tr("Has {has}.", has=has) if has else tr("No two-factor login or passkey."), tr("Password: {text}", text=low1(advice.password_text(a, ctx.now)))])]]


def build_alerts(ctx, new, resolved=(), sample=False):
    if not new and not resolved:
        return None
    order = {"critical": 0, "warning": 1}
    new = sorted(new, key=lambda a: order.get(a["severity"], 2))
    crit = [a for a in new if a["severity"] == "critical"]
    if new:
        title = tr(new[0]["title"]) + (tr(" (+{number} more)", number=len(new) - 1) if len(new) > 1 else "")
        subject = tr("Critical: {title}", title=title) if crit else tr("Alert: {title}", title=title)
    else:
        subject = tr("Back to normal: {resolved}", resolved=tr(resolved[0]['title']))
    blocks = []
    if sample:
        blocks.append({"type": "note", "text": tr("Preview: nothing needs attention right now, so these are made-up examples "
                                                  "of what an alert looks like.")})
    for a in new:
        # One alert is the headline itself; several each get their own heading.
        if len(new) > 1:
            blocks.append({"type": "rows", "items": [{"title": defang_remote(tr(a["title"]), ctx), "detail": defang_remote(tr(a["summary"]), ctx),
                                                      "pill": tr("Critical") if a["severity"] == "critical" else tr("Warning"),
                                                      "tone": "critical" if a["severity"] == "critical" else "warning"}]})
        blocks.append({"type": "facts", "items": [[tr(k), defang_remote(known(v), ctx)] for k, v in a["facts"] + protection(ctx, a)]})
        if a["advice"]:
            blocks.append({"type": "steps", "title": tr("Do this now") if a["severity"] == "critical" else tr("What to do"), "items": [tr(x) for x in a["advice"]]})
    if resolved:
        blocks.append({"type": "rows", "title": tr("Back to normal") if new else None,
                       "items": [{"title": defang_remote(tr(a["title"]), ctx), "badge": tr("Solved"), "tone": "good"} for a in resolved]})
    view = new[0]["view"] if new else resolved[0]["view"]
    title = defang_remote(tr(new[0]["title"]), ctx) if len(new) == 1 else tr("{new} things need attention", new=len(new)) if new else tr("Back to normal")
    intro = (defang_remote(tr(new[0]["summary"]), ctx) if len(new) == 1 else tr("On {site}, the most serious first.", site=ctx.site) if new
             else tr("A problem reported earlier on {site} has cleared.", site=ctx.site))
    foot = tr("Sent at once. You get one more email when a lasting problem is over.") if new else ""
    if new and all(a["kind"] == "version" for a in new):
        foot = tr("One email per version. Insights never updates anything by itself.")
    label = {"signins": tr("See the sign-ins"), "server": tr("Open Server"), "domains": tr("Open Domains"),
             "mailboxes": tr("See mailboxes")}.get(view.split("&")[0], tr("Open Insights"))
    return {"kind": "alerts", "subject": subject, "title": title, "intro": intro, "blocks": blocks,
            "button": {"label": tr("Read the release notes"), "url": new[0]["url"]} if len(new) == 1 and new[0].get("url") else
            {"label": label, "url": page(ctx, view)}, "foot": foot}


# ---------------------------------------------------------------- statistics

def _count(p, query):
    return S.logs_value(p, query + " | stats count() v")


def _sizes_at(sel, ts):
    """{mailbox: bytes} at a moment."""
    return {m.get("mailbox", "").lower(): v for m, v in S.prom_vector(f"last_over_time(mailcow_mailbox_used_bytes{{{sel}}}[6h])", at=int(ts))}


def own_tip(ctx, steps):
    """The one account suggestion for this report: whichever was shown longest ago, and none within a month of the last."""
    shown = ctx.tips or {}
    todo = [x for x in steps if not x["done"]]
    if not todo or ctx.now - max(shown.values(), default=0) < TIP_DAYS * 86400:
        return None
    return min(todo, key=lambda x: shown.get(x["key"], 0))


def build_stats(ctx, period):
    import cleanup
    s = ctx.scope()
    prev = period.previous()
    monthly = getattr(period, "every", "") == "monthly"
    words = tr("in {month}", month=period.month()) if monthly else tr("last week")
    recv = S.L(S.INBOUND, s.addr("to"))
    sent = S.OUTBOUND if s.everything else S.L(S.QUEUED, s.addr("from"))
    caught = S.L(S.inbound_spam(s), S.SPAM_ACTIONS)
    login = S.L("service:login", s.addr("user"))
    reports = S.L("service:dmarc", s.domain_field("domain"))

    jobs = {
        "recv": lambda: _count(period, recv), "recv0": lambda: _count(prev, recv),
        "sent": lambda: _count(period, sent), "sent0": lambda: _count(prev, sent),
        "spam": lambda: _count(period, caught), "spam0": lambda: _count(prev, caught),
        "todo": lambda: S.attention(s, period),
        "failed": lambda: S.logs_value(period, login + " result:failed | stats sum(n) v"),
    }
    if ctx.role == "user":
        jobs["steps"] = lambda: S.safety_steps(s)
        jobs["where"] = lambda: {r.get("country") or "": S.num(r.get("v")) for r in S.logs_rows(period, login + " result:success | stats by (country) sum(n) v")}
    else:
        jobs["start"] = lambda: _sizes_at(s.prom(), period.start)
        jobs["end"] = lambda: _sizes_at(s.prom(), min(period.end, ctx.now))
        jobs["passed"] = lambda: {(r.get("result"), r.get("own_server")): S.num(r.get("v"))
                                  for r in S.logs_rows(period, reports + " | stats by (result, own_server) sum(n) v")}
    res = {}
    with ThreadPoolExecutor(8) as pool:
        futures = {k: pool.submit(carry(fn)) for k, fn in jobs.items()}
        for k, f in futures.items():
            try:
                res[k] = f.result()
            except Exception as e:  # one failed number must not stop the report
                print(f"stats {k}: {e}", flush=True)
                res[k] = None

    def g(k):
        return res.get(k) or 0

    # What to do comes first: the same list as what needs attention on Home.
    # What the rest of the report says anyway is left out.
    remind = ctx.now - max((ctx.tips or {}).values(), default=0) >= TIP_DAYS * 86400
    todo = [it for it in res["todo"] or [] if (remind or not it.get("tip")) and not it.get("page_only")]
    rows, tips = advice_rows(ctx, todo), ["accounts"] if any(it.get("tip") for it in todo) else []
    step = own_tip(ctx, res.get("steps") or [])
    if step:
        rows.append({"pill": tr("Tip"), "tone": "accent", "title": step["todo"], "detail": step["detail"], "link": (step["action"], ctx.base + step["url"])})
        tips = [step["key"]]
    if rows:
        headline = look_count(len(rows))
    else:
        headline = tr("All is well") if res["todo"] is not None else tr("Your mail report")
    blocks = [{"type": "rows", "items": rows}] if rows else []
    stats = {"type": "stats", "title": tr("The month") if monthly else tr("The week"), "items": [
        {"label": tr("Received"), "value": n(g("recv")), "note": change(g("recv"), g("recv0"))},
        {"label": tr("Sent"), "value": n(g("sent")), "note": change(g("sent"), g("sent0"))},
        {"label": tr("Spam caught"), "value": n(g("spam")), "note": change(g("spam"), g("spam0"))},
    ]}
    qitems = [it for it in quarantine() if period.start <= it["created"] < period.end and it["action"] == "reject"
              and in_scope(ctx.role, ctx.login, ctx.domains, it["rcpt"])]

    if ctx.role == "user":
        summary = storage_summary(ctx.login)
        m = mailbox(ctx.login, ctx.dir) or {}
        # Only what is worth the trouble: at least a hundredth of the mailbox.
        ways = [w for w in advice.room(summary)["ways"] if w["bytes"] >= max(50 * advice.MIB, 0.01 * (m.get("quota") or 0))][:3]
        if ways:
            blocks.append({"type": "rows", "title": tr("Worth cleaning up now"), "items": way_rows(ctx, ways),
                           **({"more": (tr("Let Insights do this regularly"), page(ctx, "clean&tab=auto"))}
                              if "cleanup" in ctx.cfg["allow"].get("user", []) and not ctx.prefs["cleanup"]["on"] else {})})
        gone, freed = cleanup.moved(ctx.login, period.start, period.end)
        if gone:
            blocks.append({"type": "text", "text": tr("Regular cleanup moved {gone} ({freed}) to Trash in this period.", gone=many(gone, 'old message'), freed=size(freed))})
        blocks.append({**stats, "title": tr("Your month") if monthly else tr("Your week")})
        kept = {}
        for day, cats in ((summary or {}).get("arrived") or {}).items():
            at = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=ctx.tz).timestamp()
            if period.start <= at < period.end:
                for c, k in cats.items():
                    kept[c] = kept.get(c, 0) + k
        if sum(kept.values()):
            blocks.append({"type": "text", "text": tr("Still in your folders from this period: {kept}.", kept=listing(f'{n(kept[c])} {low(name)}' for c, name in advice.CATEGORIES if kept.get(c)))})
        never = advice.rarely_opened(summary)
        if never:
            blocks.append({"type": "rows", "title": tr("Newsletters you rarely open"), "items": [
                {"title": defang((x.get("name") or x["from"])[:60]), "detail": tr("{last} in the last 3 months", last=many(x['last90'], 'message'))} for x in never[:3]],
                "more": (tr("Unsubscribe in Insights") if len(never) <= 3 else tr("See all {never} and unsubscribe", never=len(never)), page(ctx, advice.storage_link("rarely")))})
        where = {c: v for c, v in (res.get("where") or {}).items() if v}
        total, home = sum(where.values()), where.get(S.HOME_COUNTRY, 0) if S.HOME_COUNTRY else 0
        away = [c for c, _ in sorted(where.items(), key=lambda x: -x[1]) if c and c != S.HOME_COUNTRY]
        line = tr("No sign-ins.") if not total else f"{many(total, 'sign-in')}" + (
            tr(", all from your own country.") if home == total else
            tr(", {total} from abroad ({away}).", total=n(total - home), away=', '.join(away[:5])) if S.HOME_COUNTRY and away else ".")
        if home != total and away:
            line += tr(" Phones, VPNs and mail apps can show up as another country.")
        if g("failed"):
            line += tr(" {g} with a wrong password{mostly}", g=many(g('failed'), 'attempt'), mostly=tr(", mostly bots that guess passwords at any address they know.") if g("failed") >= 20 else ".")
        blocks.append({"type": "text", "title": tr("Your account"), "text": line})
        subject = tr("Your mail {words}: {headline}", words=words, headline=low1(headline))
        foot = (tr("Links open the right page in Insights, after you sign in with your email address and webmail password.{the}", the=tr(" The tip about your account changes from report to report, and stops when everything is set up.") if step else ""))
    else:
        start, end = res.get("start") or {}, res.get("end") or {}
        boxes = {m["username"]: m for m in ctx.mailboxes()}
        # Only growth that means something: at least a hundredth of the mailbox's quota in this period.
        grew = sorted(((end[b] - start[b], b) for b in end if b in start and b in boxes
                       and end[b] - start[b] >= max(50 * advice.MIB, 0.01 * boxes[b]["quota"])), reverse=True)[:5]
        if grew:
            blocks.append({"type": "rows", "title": tr("Mailboxes that grew the most"), "items": [
                {"title": b, "detail": tr("{boxes}% full", boxes=fnum(100 * boxes[b]['used'] / boxes[b]['quota'], ".0f")) if boxes[b]["quota"] else tr("No limit"),
                 "badge": "+" + size(d)} for d, b in grew]})
        blocks.append(stats)
        wide = next((c for c in advice.campaigns(qitems) if c["mailboxes"] >= 3), None)
        if wide:
            blocks.append({"type": "text", "text": tr("The widest spam campaign went to {wide} mailboxes in {wide2}, all "
                                                      "held: “{defang}”.", wide=wide['mailboxes'], wide2=many(len(wide['items']), 'message'), defang=defang((wide['subject'] or tr("(no subject)"))[:80]))})
        passed = res.get("passed") or {}
        total = sum(passed.values())
        if total:
            good = sum(v for (r, _), v in passed.items() if r == "pass")
            fake = sum(v for (r, own), v in passed.items() if r != "pass" and own != "yes")
            blocks.append({"type": "text", "title": tr("Mail in your domains' names"),
                           "text": tr("Other providers reported {total}; {good}% passed the sender check.{fake}", total=many(total, 'message'), good=fnum(100 * good / total, ".0f"), fake=tr(" {fake} came from servers that are not yours, usually someone faking your address.", fake=many(fake, 'message')) if fake else "")})
        if g("failed"):
            blocks.append({"type": "text", "title": tr("Sign-ins"), "text": tr("{g} with a wrong password. Most come from bots; the worst "
                                                               "addresses are blocked automatically.", g=many(g('failed'), 'attempt'))})
        if ctx.role == "admin" and res["todo"] is not None:
            bad = {it.get("about") for it in res["todo"]}
            fine = [tr(name) for name in ("mail queue", "blocklists", "services", "certificate", "disk space", "DNS records") if name not in bad]
            if fine:
                blocks.append({"type": "text", "text": tr("All well: {fine}.", fine=listing(fine))})
        subject = tr("Mail report for {audience}: {headline}", audience=ctx.audience(), headline=low1(headline))
        foot = tr("Covers only the domains you manage.") if ctx.role == "domainadmin" else ""
    intro = period.label + ("" if ctx.role == "user" else f", {ctx.audience()}, {many(len(ctx.mailboxes()), 'mailbox', 'mailboxes')}") + \
        (tr(". Changes are compared with {period}.", period=tr(period.prev_label)) if getattr(period, "prev_label", "") else ".")
    return {"kind": "stats", "subject": subject, "title": headline, "intro": intro, "blocks": blocks, "tips": tips,
            "button": {"label": tr("Open Insights"), "url": ctx.base + "/insights/"}, "foot": foot}


# ---------------------------------------------------------------- languages

MAIL_DAYS = 30      # how long a sent email can be read in another language


def language(store, login, session=None):
    """The language of Insights for a login: their own choice, the one of their session, or the site's."""
    return store.language(login) or (i18n.pick(session) if session and session[:2].lower() in i18n.LANGS else store.config()["lang"])


def mail_language(store, login):
    """The language of their emails: their own choice, the one their webmail is in, or the site's."""
    mine = store.language(login)
    webmail = (mailbox(login) or {}).get("lang") or ""
    return mine or (webmail if webmail in i18n.LANGS else store.config()["lang"])


def gets_mail(store, login, role):
    prefs = effective(login, role, store.config(), store.prefs(login))
    return bool(recipient(login, role, store.prefs(login))) and any(p["on"] for p in prefs.values())


def mail_token(store, mid):
    return f"{mid}.{_b64(hmac.new(_link_secret(store), b'mail:' + mid.encode(), hashlib.sha256).digest()[:24])}"


def mail_opened(store, token):
    mid = token.split(".")[0]
    return store.mail(mid) if hmac.compare_digest(token, mail_token(store, mid)) else None


def mail_page(store, token, lang):
    """A sent email in a language, opened from the email itself without signing in. It shows only that email. Opening it
    changes nothing, as mail scanners open links too; the button above it does (mail.js)."""
    got = mail_opened(store, token)
    if not got or lang not in got["pages"]:
        return None
    with i18n.use(lang):
        links = " · ".join(f"<b>{_e(name)}</b>" if x == lang else f'<a href="{x}" style="color:{C["accent"]}">{_e(name)}</a>'
                           for x, name in sorted(i18n.LANGS.items(), key=lambda p: p[1]) if x in got["pages"])
        button = (f'<span id="offer">{_e(tr("Do you want all emails from Insights in English from now on?"))} <button id="always" type="button" data-lang="{lang}" '
                  f'style="margin-left:6px;padding:7px 14px;border:0;border-radius:8px;background:{C["accent"]};color:#fff;font:600 14px {FONT};cursor:pointer">'
                  f'{_e(tr("Yes, use English"))}</button></span><span id="done" hidden>{_e(tr("Saved. Your emails from Insights come in English from now on."))}</span>'
                  f'<span id="error" hidden style="color:{C["critical"]}">{_e(tr("That did not work."))}</span>') if mail_language(store, got["login"]) != lang else ""
        bar = (f'<div style="background:{C["card"]};border-bottom:1px solid {C["border"]};padding:12px 16px;font:14px/1.6 {FONT};color:{C["text"]};text-align:center">'
               f'<div>{links}</div>{"<div style=margin-top:6px>" + button + "</div>" if button else ""}</div><script src="/insights/static/mail.js" defer></script>')
    return re.sub(r"(<body[^>]*>)", lambda m: m.group(1) + bar, got["pages"][lang], count=1)


# ---------------------------------------------------------------- rendering

C = {"bg": "#f4f5f7", "card": "#ffffff", "border": "#e3e5e8", "text": "#16181b", "text2": "#52565c", "muted": "#7c8087",
     "accent": "#2a78d6", "soft": "#f7f8fa", "warning": "#a86800", "critical": "#c42f2f", "good": "#1a7f45", "track": "#eceef1"}
TINT = {"critical": "#fbe9e9", "warning": "#fbf1dd", "accent": "#e7f0fb", "good": "#e4f4ea"}
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
KIND_NAMES = Words({"quota": "quota warnings", "quarantine": "quarantine summaries", "stats": "mail reports", "alerts": "alerts",
              "cleanup": "cleanup emails"})


def _e(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def _link(link):
    return f'<a href="{_e(link[1])}" style="color:{C["accent"]};text-decoration:none;font-weight:600">{_e(link[0])}</a>'


def _meter(pct, color, height):
    """A horizontal bar made of table cells, which every mail client draws. The cells get an explicit contrasting text
    colour: spam filters count cells whose text colour matches their background as hidden text."""
    fill = max(1, min(100, round(pct)))
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:separate;border-radius:{height // 2}px;overflow:hidden">'
            f'<tr><td width="{fill}%" style="height:{height}px;background:{color};color:{C["card"]};font-size:0;line-height:0">&nbsp;</td>'
            + (f'<td style="height:{height}px;background:{C["track"]};color:{C["text"]};font-size:0;line-height:0">&nbsp;</td>' if fill < 100 else "") + "</tr></table>")


def _row(it, first):
    """One line of a list: title and details on the left, a number, badge or link on the right. Never wider than a phone."""
    pill = (f'<span style="display:inline-block;background:{TINT.get(it.get("tone"), C["track"])};color:{C.get(it.get("tone"), C["text2"])};'
            f'font-size:12px;font-weight:600;padding:1px 8px;border-radius:8px;margin-right:6px">{_e(it["pill"])}</span>' if it.get("pill") else "")
    lines = it.get("lines") or ([it["detail"]] if it.get("detail") else [])
    under = "".join(f'<div style="font-size:13px;color:{C["text2"]};margin-top:2px">{_e(t)}</div>' for t in lines)
    border = "" if first else f"border-top:1px solid {C['border']};"
    left = f'padding:10px 0;vertical-align:top;font-size:14px;line-height:1.4;color:{C["text"]};overflow-wrap:anywhere;word-break:normal'
    if pill:    # longer texts: the link goes below, so the words keep the full width of a phone
        link = f'<div style="margin-top:4px">{_link(it["link"])}</div>' if it.get("link") else ""
        return f'<tr><td colspan="2" style="{border}{left}">{pill}<b style="font-weight:600">{_e(it["title"])}</b>{under}{link}</td></tr>'
    right = []
    if it.get("value"):
        right.append(f'<div style="font-size:14px;color:{C["text"]}">{_e(it["value"])}</div>')
    if it.get("badge"):
        right.append(f'<div style="font-size:13px;font-weight:600;color:{C.get(it.get("tone"), C["text"])}">{_e(it["badge"])}</div>')
    if it.get("link"):
        right.append(f'<div style="font-size:14px">{_link(it["link"])}</div>')
    graph = f'<tr><td colspan="2" style="padding:0 0 14px">{_graph(it["graph"])}</td></tr>' if it.get("graph") else ""
    return (f'<tr><td style="{border}{left}">{_e(it["title"])}{under}</td>'
            f'<td style="{border}padding:10px 0 10px 12px;vertical-align:top;text-align:right;white-space:nowrap;line-height:1.4">{"".join(right)}</td></tr>{graph}')


def _graph(g, height=72, columns=64):
    """A line graph made of table cells, as mail programs show no drawings: solid for the past, dotted for what is
    expected, and 100% as the line at the top. The scale starts just below the lowest point, so slow growth is visible."""
    past, ahead = g["past"], g["ahead"]
    step = max(1, math.ceil((len(past) + len(ahead)) / columns))
    past = past[::-1][::step][::-1]             # always keeps today
    ahead = ahead[step - 1::step]
    low_ = max(0, min(90, 5 * math.floor((min(past) - 2) / 5)))
    top = max(100, max(past))

    def drop(v):
        return round((height - 4) * (top - v) / (top - low_))
    cells, last = [], None
    for v in past:                              # days on the same level share one cell, which keeps the email small
        if cells and drop(v) == last:
            cells[-1][1] += 1
        else:
            cells.append([drop(v), 1])
            last = drop(v)
    line = "".join(f'<td colspan="{n}" valign="top"><div style="margin-top:{d}px;border-top:3px solid {C["accent"]}"></div></td>' for d, n in cells)
    dots = "".join(f'<td valign="top"><div style="margin-top:{drop(v)}px;border-top:3px solid {C["warning"]}"></div></td>' if i % 2 else "<td></td>"
                   for i, v in enumerate(ahead))
    count = len(past) + len(ahead)
    share = round(100 * len(past) / count)
    small = f'font-size:11px;line-height:1.3;color:{C["muted"]}'
    sizes = f'<tr>{"<td></td>" * count}</tr>'   # an empty first row gives every day the same width
    end = (f'<td width="{100 - share}%" style="{small};text-align:right;white-space:nowrap">{_e(g["when"]) if share <= 82 else ""}&nbsp;</td>' if ahead else "")
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-top:6px"><tr>'
            f'<td width="36" valign="top" style="width:36px;height:{height}px;{small}">{pct(100)}<div style="margin-top:{height - 28}px">{pct(low_)}</div></td>'
            f'<td valign="top" style="border-top:1px solid {C["critical"]};border-bottom:1px solid {C["border"]}">'
            f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="table-layout:fixed;font-size:0;line-height:0;height:{height}px">'
            f'{sizes}<tr>{line}{dots}</tr></table></td></tr><tr><td></td><td style="padding-top:3px">'
            f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="table-layout:fixed"><tr><td style="{small}">{_e(g["from"])}</td>'
            f'<td width="{max(share - 25, 10) if end else 50}%" style="{small};text-align:right">{_e(tr("Today"))}</td>{end}</tr></table></td></tr></table>'
            + (f'<div style="margin-top:4px;font-size:13px;line-height:1.4;color:{C["text2"]}">{_e(g["note"])}</div>' if g["note"] else ""))


def _block_html(b):
    if b["type"] == "note":
        return f'<p style="margin:0 0 14px;padding:10px 12px;background:{C["soft"]};border-radius:8px;color:{C["text2"]};font-size:13px">{_e(b["text"])}</p>'
    if b["type"] == "text":
        return f'<p style="margin:8px 0;color:{C["text2"]};font-size:14px;line-height:1.5">{_e(b["text"])}</p>'
    if b["type"] == "rows":
        more = f'<p style="margin:4px 0 0;font-size:14px">{_link(b["more"])}</p>' if b.get("more") else ""
        return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse">'
                f'{"".join(_row(it, i == 0) for i, it in enumerate(b["items"]))}</table>{more}')
    if b["type"] == "graph":
        return f'<div style="margin:14px 0 6px">{_graph(b)}</div>'
    if b["type"] == "meter":
        return f'<div style="margin:14px 0 6px">{_meter(b["pct"], C["critical"] if b["pct"] >= 95 else C["warning"] if b["pct"] >= 80 else C["accent"], 10)}</div>'
    if b["type"] == "bars":
        top = max(v for _, v in b["items"]) or 1
        cell = f"padding:4px 0;font-size:13px;color:{C['text']}"
        return ('<table role="presentation" width="100%" cellspacing="0" cellpadding="0">' + "".join(
            f'<tr><td width="104" style="width:104px;{cell}">{_e(name)}</td><td style="{cell};padding-right:10px">{_meter(100 * v / top, C["accent"], 8)}</td>'
            f'<td width="72" style="width:72px;{cell};text-align:right;white-space:nowrap">{_e(size(v))}</td></tr>' for name, v in b["items"]) + "</table>")
    if b["type"] == "stats":
        return ('<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="table-layout:fixed;border-collapse:separate"><tr>' + "".join(
            f'<td style="vertical-align:top;padding:10px;background:{C["soft"]};border:2px solid {C["card"]};border-radius:8px;font-size:12px;line-height:1.35;color:{C["text2"]}">'
            f'{_e(it["label"])}<div style="font-size:19px;font-weight:700;color:{C["text"]}">{_e(it["value"])}</div>{_e(it.get("note") or "")}</td>'
            for it in b["items"]) + "</tr></table>")
    if b["type"] == "facts":
        return ('<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse">' + "".join(
            f'<tr><td width="38%" style="width:38%;{"" if i == 0 else "border-top:1px solid " + C["border"] + ";"}padding:8px 12px 8px 0;vertical-align:top;font-size:13px;color:{C["text2"]}">{_e(k)}</td>'
            f'<td style="{"" if i == 0 else "border-top:1px solid " + C["border"] + ";"}padding:8px 0;vertical-align:top;font-size:14px;color:{C["text"]};overflow-wrap:anywhere">{_e(v)}</td></tr>'
            for i, (k, v) in enumerate(b["items"])) + "</table>")
    if b["type"] == "steps":
        return (f'<ol style="margin:0;padding-left:20px;color:{C["text"]};font-size:14px;line-height:1.6">' +
                "".join(f"<li>{_e(i)}</li>" for i in b["items"]) + "</ol>")
    raise ValueError(b["type"])


def render_html(msg, ctx, why):
    out = []
    for b in msg["blocks"]:
        if b.get("title"):
            out.append(f'<h2 style="margin:24px 0 6px;font-size:15px;font-weight:700;color:{C["text"]}">{_e(b["title"])}</h2>')
        elif out and b["type"] == "rows":
            out.append('<div style="height:20px;line-height:20px;font-size:14px">&nbsp;</div>')
        out.append(_block_html(b))
    button = msg.get("button")
    btn = (f'<p style="margin:24px 0 4px"><a href="{_e(button["url"])}" style="display:inline-block;background:{C["accent"]};color:#ffffff;'
           f'text-decoration:none;font-weight:600;padding:10px 18px;border-radius:8px;font-size:14px">{_e(button["label"])}</a></p>') if button else ""
    foot = f'<p style="margin:18px 0 0;font-size:13px;line-height:1.5;color:{C["muted"]}">{_e(msg["foot"])}</p>' if msg.get("foot") else ""
    change, settings = msg.get("settings") or (tr("Change or turn off these emails in Insights"), page(ctx, "emails"))
    read = "".join(f'<br>{_e(text)} {links}' for text, links in [(tr("Read this in"), " · ".join(
        f'<a href="{_e(ctx.read_in(x))}" style="color:{C["muted"]}">{_e(name)}</a>' for x, name in sorted(i18n.LANGS.items(), key=lambda p: p[1]) if x != i18n.current()))]) if ctx.read_in else ""
    return f"""<!doctype html><html lang="{i18n.current()}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>{_e(msg['subject'])}</title></head>
<body style="margin:0;padding:0;background:{C['bg']};font-family:{FONT};color:{C['text']}">
<div style="display:none;max-height:0;overflow:hidden">{_e(msg.get('intro', ''))}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{C['bg']}"><tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:640px">
<tr><td style="padding:0 4px 12px;font-size:14px;font-weight:700;color:{C['text']}">
<span style="display:inline-block;width:10px;height:10px;border-radius:3px;background:{C['accent']};margin-right:7px"></span>Insights
<span style="font-weight:400;color:{C['muted']}"> · {_e(ctx.dir.get('hostname', ''))}</span></td></tr>
<tr><td style="background:{C['card']};border:1px solid {C['border']};border-radius:12px;padding:22px 22px 20px">
<h1 style="margin:0 0 6px;font-size:20px;line-height:1.3;color:{C['text']}">{_e(msg['title'])}</h1>
<p style="margin:0 0 10px;color:{C['text2']};font-size:14px;line-height:1.5">{_e(msg.get('intro', ''))}</p>
{''.join(out)}{btn}{foot}
</td></tr>
<tr><td style="padding:14px 6px;font-size:12px;line-height:1.5;color:{C['muted']}">{_e(why)}
<a href="{_e(settings)}" style="color:{C['muted']}">{_e(change)}</a>.{read}</td></tr>
</table></td></tr></table></body></html>"""


def graph_text(g):
    was, now = f"{g['past'][0]:.0f}", f"{g['past'][-1]:.0f}"
    return ["  " + tr("{day}: {was}% full, today: {now}%", day=g["from"], was=was, now=now)] + \
        (["  " + cap(g["note"].split(": ", 1)[-1])] if g["note"] else [])     # no dots in a text


def render_text(msg, ctx, why):
    lines = [msg["title"], "", msg.get("intro", ""), ""]
    for b in msg["blocks"]:
        if b.get("title"):
            lines += [b["title"].upper(), ""]
        if b["type"] in ("note", "text"):
            lines.append(b["text"])
        elif b["type"] == "rows":
            for it in b["items"]:
                right = " · ".join(x for x in (it.get("value"), it.get("badge")) if x)
                lines.append("- " + (f"{it['pill']}: " if it.get("pill") else "") + it["title"] + (f" ({right})" if right else ""))
                lines += [f"  {t}" for t in it.get("lines") or ([it["detail"]] if it.get("detail") else [])]
                if it.get("graph"):
                    lines += graph_text(it["graph"])
                if it.get("link"):
                    lines.append(f"  {it['link'][0]}: {it['link'][1]}")
            if b.get("more"):
                lines.append(f"{b['more'][0]}: {b['more'][1]}")
        elif b["type"] == "graph":
            lines += graph_text(b)
        elif b["type"] == "meter":
            lines.append(tr("{pct}% full", pct=f"{b['pct']:.0f}"))
        elif b["type"] == "bars":
            lines += [f"{name}: {size(v)}" for name, v in b["items"]]
        elif b["type"] == "stats":
            lines += [f"{it['label']}: {it['value']}" + (f" ({it['note']})" if it.get("note") else "") for it in b["items"]]
        elif b["type"] == "facts":
            lines += [f"{k}: {v}" for k, v in b["items"]]
        elif b["type"] == "steps":
            lines += [f"{i}. {t}" for i, t in enumerate(b["items"], 1)]
        lines.append("")
    if msg.get("button"):
        lines += [f"{msg['button']['label']}: {msg['button']['url']}", ""]
    if msg.get("foot"):
        lines += [msg["foot"], ""]
    change, settings = msg.get("settings") or (tr("Change or turn off these emails"), page(ctx, "emails"))
    lines += ["--", why, f"{change}: {settings}"]
    if ctx.read_in:
        lines += [f"{name}: {ctx.read_in(x)}" for x, name in i18n.LANGS.items() if x != i18n.current()]
    return "\n".join(lines)


def why_text(ctx, kind):
    if ctx.role == "user":
        return tr("You get these {kind_names} for {login} from Insights on {dir}.", kind_names=KIND_NAMES[kind], login=ctx.login, dir=ctx.dir.get('hostname', ''))
    who = tr("domain administrator") if ctx.role == "domainadmin" else tr("administrator")
    return tr("You get these {kind_names} as {who} {login} on {site}.", kind_names=KIND_NAMES[kind], who=who, login=ctx.login, site=ctx.site)


def _in_all(ctx, make, mine, pages):
    """Builds an email in every language, the recipient's first; fills `pages` and returns theirs, or None when there is
    nothing to send. Trouble with another language never holds up the email itself."""
    out = None
    for lang in sorted(i18n.LANGS, key=lambda x: x != mine):
        with i18n.use(lang):
            try:
                msg = make()
                if not msg:
                    return None
                why = why_text(ctx, msg["kind"])
                pages[lang] = render_html(msg, ctx, why)
                out = out or {**msg, "text": render_text(msg, ctx, why)}
            except Exception as e:
                if lang == mine:
                    raise
                print(f"email in {lang}: {type(e).__name__} {e}", flush=True)
    return out


def send(ctx, make, to, test=False, store=None):
    """Sends one email in the recipient's language; make() builds it, or returns None when there is nothing to send, and
    then so does this. Returns the subject. The other languages are built at the same moment and
    kept for a while, so that the links below it open this very email in another language."""
    cfg = ctx.cfg
    frm = sender(cfg)
    if not frm:
        raise RuntimeError("no sender address configured")
    store = store or _store()
    mine, mid, pages = mail_language(store, ctx.login), secrets.token_hex(16), {}
    ctx.read_in = lambda lang: f"{ctx.base}/insights/q/mail/{mail_token(store, mid)}/{lang}"
    reused = S.ANSWERS.set({})          # the other languages ask the same questions again
    try:
        msg = _in_all(ctx, make, mine, pages)
    finally:
        S.ANSWERS.reset(reused)
    if not msg:
        return None
    with i18n.use(mine):
        ctx.subject = msg["subject"] = (tr("[Test] ") if test else "") + msg["subject"]
    m = EmailMessage()
    m["From"] = formataddr((cfg.get("from_name") or "Insights", frm))
    m["To"] = to
    m["Subject"] = msg["subject"]
    m["Date"] = formatdate()
    m["Message-ID"] = make_msgid("insights", frm.rsplit("@", 1)[1])
    m["Auto-Submitted"] = "auto-generated"
    m["X-Auto-Response-Suppress"] = "All"
    m["X-Insights-Notification"] = msg["kind"]
    m.set_content(msg["text"])
    m.add_alternative(pages[mine], subtype="html")
    m["Content-Language"] = mine            # last: adding a part moves the Content- headers into the first one
    store.keep_mail(mid, ctx.login, pages)
    # Loopback to mailcow's postfix, which treats it as a trusted local client: it signs with DKIM
    # and delivers or relays like any other mail sent from this server.
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, local_hostname=ctx.dir.get("hostname") or None, timeout=60) as smtp:
        smtp.send_message(m, from_addr=frm, to_addrs=[to])
    return m["Subject"]


# ---------------------------------------------------------------- entry points used by both sides

def context_for(store, login, role=None, domains=None, overrides=None):
    """Context for a login. role/domains given by the web app (from the live session) or looked up in the export."""
    cfg = store.config()
    if role is None:
        ident = identity(login)
        if not ident:
            return None
        role, domains = ident
    saved = store.prefs(login)
    prefs = effective(login, role, cfg, saved)
    if overrides:
        for k, v in overrides.items():
            prefs[k] = clean_kind(k, v, prefs[k])
    return Ctx(login, role, domains, cfg, prefs, recipient(login, role, saved))


def build(ctx, kind, preview=True):
    if kind == "quota":
        return build_quota(ctx, preview=preview)
    if kind == "quarantine":
        every = ctx.prefs["quarantine"]["every"]
        return build_quarantine(ctx, quarantine_items(ctx, since=ctx.now - quarantine_window(every)), preview=preview)
    if kind == "stats":
        return build_stats(ctx, last_period(ctx.prefs["stats"]["every"], ctx.tz, ctx.now))
    if kind == "alerts":
        found = alerts_for(ctx, alerts.detect(ctx.now))
        return build_alerts(ctx, found or [dict(a) for a in alerts.EXAMPLES], sample=not found)
    if kind == "cleanup":
        import cleanup      # here, because it builds on this module
        return cleanup.build_example(ctx)
    raise ValueError(kind)


def preview_html(ctx, kind):
    msg = build(ctx, kind, preview=True)
    if not msg:
        msg = {"kind": kind, "subject": tr("Nothing to send"), "title": tr("Nothing to send right now"),
               "intro": tr("There is nothing in scope for this notification yet, so no email would go out."), "blocks": [], "button": None}
    return render_html(msg, ctx, why_text(ctx, kind)), msg["subject"]
