#!/usr/bin/env python3
"""Insights for mailcow: role-scoped mail statistics behind mailcow's own login.

Listens on a Unix socket that only mailcow's nginx can reach. nginx asks mailcow's
php-fpm who the visitor is (auth_request) and passes the answer as headers:

  X-Insights-User     the mailcow login (mailbox address or admin name)
  X-Insights-Role     admin | domainadmin | user
  X-Insights-Domains  domains a domain admin manages, or the user's own domain
  X-Insights-Key      shared secret proving the request came through that nginx config

Every query is built here, with the visitor's scope added before it reaches
VictoriaLogs or VictoriaMetrics; the browser only picks a view, a time range and,
within its scope, a domain.
"""
import base64
import contextvars
import hashlib
import hmac
import html
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import socketserver
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler

# -I leaves the script's own directory off sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import advice  # noqa: E402
import cleanup  # noqa: E402
import i18n  # noqa: E402
import notify  # noqa: E402
from i18n import Words, carry, digits, fnum, known, low, low1, mark, tr  # noqa: E402

VL = os.environ.get("INSIGHTS_VL", "http://127.0.0.1:9428")
VM = os.environ.get("INSIGHTS_VM", "http://127.0.0.1:8428")
SOCKET = os.environ.get("INSIGHTS_SOCKET", "/run/insights/insights.sock")
KEY = open(os.environ.get("INSIGHTS_KEY_FILE", "/run/secrets/insights_key")).read().strip()
# VictoriaLogs and VictoriaMetrics ask for a password, as every program on the server can reach them.
STORE_KEY = open(os.environ.get("INSIGHTS_STORE_KEY_FILE", "/run/secrets/store_key")).read().strip()
STORE_LOGIN = {"Authorization": "Basic " + base64.b64encode(f"insights:{STORE_KEY}".encode()).decode()}
STORE = None  # notification settings; opened in main(), the notifier opens its own
HOME_COUNTRY = os.environ.get("INSIGHTS_HOME_COUNTRY", "").strip().upper()
BANS_FILE = os.environ.get("INSIGHTS_BANS_FILE", "/state/bans/bans.json")
KEEP_DAYS = int(os.environ.get("INSIGHTS_KEEP_DAYS") or 400)     # how long the logs are kept
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CACHE_SECONDS = 60
_cache_lock = threading.Lock()

# (span, bucket) in seconds.
RANGES = {
    "24h": (86400, 3600),
    "7d": (7 * 86400, 3 * 3600),
    "30d": (30 * 86400, 86400),
    "90d": (90 * 86400, 86400),
    "6m": (182 * 86400, 86400),
    "1y": (364 * 86400, 7 * 86400),
}

# Per role: the pages in the menu, in order, and the tabs on each. A page only asks for what the open tab shows.
# "-" draws a line in the menu.
MENU = {
    "admin": [("home", ""), ("spam", "held threats filter checks"), ("mailboxes", "all growth"), ("domains", "all who why"),
              ("flow", "traffic delivery refused"), ("signins", "in tries blocked"), ("server", "status services load"), ("-", ""),
              ("types", ""), ("emails", "mine everyone")],
    "domainadmin": [("home", ""), ("spam", "held threats filter checks"), ("mailboxes", "all growth"), ("domains", "all who why"),
                    ("flow", "traffic refused"), ("signins", "in tries blocked"), ("-", ""), ("emails", "")],
    "user": [("home", ""), ("clean", "tips browse auto log"), ("spam", "held stopped filter teach"), ("account", "safe in tries"), ("emails", "")],
}
PAGES = Words({
    "home": ({"": "Home"}, {"": ""}),
    "spam": ({"": "Spam"}, {"": "What the filter stopped, and what may be genuine.", "user": "What was kept away from you, and how to teach the filter."}),
    "mailboxes": ({"": "Mailboxes"}, {"": "Space, protection and use in one list. Open a mailbox to see everything about it."}),
    "domains": ({"": "Domains"}, {"": "Whether others can trust mail from your domains, and who else uses their names."}),
    "flow": ({"": "Mail flow"}, {"": "What comes in, what goes out, and whether it arrives."}),
    "signins": ({"": "Sign-ins"}, {"": "Who gets in, who tries to, and who has been shut out."}),
    "server": ({"": "Server"}, {"": "Whether the mail server itself is running as it should."}),
    "types": ({"": "Sender types"}, {"": "What kind of business is behind each domain that sends mail here. Clean up uses it to sort mail into categories."}),
    "emails": ({"": "Emails", "admin": "Settings"}, {"": "Choose what Insights emails you about. Nothing is sent until you turn it on.",
                                                     "admin": "Your own emails from Insights, and what applies to everyone."}),
    "clean": ({"": "Clean up"}, {"": ""}),
    "account": ({"": "Account"}, {"": "How well your account is protected, and who has used it."}),
})
TABS = Words({
    "spam": {"held": "Held", "threats": "Threats", "stopped": "What was stopped", "filter": "Spam filter", "checks": "Sender checks", "teach": "Teach the filter"},
    "mailboxes": {"all": "All mailboxes", "growth": "Growth"},
    "domains": {"all": "All domains", "who": "Who sends as you", "why": "Why mail fails"},
    "flow": {"traffic": "Traffic", "delivery": "Delivery", "refused": "Refused"},
    "signins": {"in": "Sign-ins", "tries": "Attacks", "blocked": "Blocked"},
    "server": {"status": "Status", "services": "Services", "load": "Load"},
    "emails": {"mine": "My emails", "everyone": "Emails for everyone"},
    "clean": {"tips": "Suggestions", "browse": "Browse", "auto": "Automatic", "log": "Log"},
    "account": {"safe": "Protection", "in": "Your sign-ins", "tries": "Attempts by others"},
})
# Where the period and the choice of domain make a difference.
RANGED = {"home", "spam/threats", "spam/stopped", "spam/filter", "spam/checks", "mailboxes/growth", "domains/who", "domains/why", "flow/traffic",
          "flow/delivery", "flow/refused", "signins/in", "signins/tries", "signins/blocked", "server/load", "account/in", "account/tries"}
PER_DOMAIN = {"home", "spam/held", "spam/threats", "spam/filter", "spam/checks", "mailboxes/all", "mailboxes/growth", "domains/who", "domains/why",
              "flow/traffic", "flow/refused", "signins/in", "signins/tries", "signins/blocked"}
# The Grafana dashboard with more about a page; administrators get a link to it.
GRAFANA = {"flow": "mail-traffic", "domains": "dmarc", "signins": "login-security", "mailboxes": "mailboxes", "server": "mail-health"}


def menu(role, without=()):
    """The menu of a role as the page needs it: titles and tabs in the language in use. without: tabs to leave out."""
    out = []
    for page, tabs in MENU[role]:
        if page == "-":
            out.append({"id": "-"})
            continue
        title, intro = PAGES[page]
        def flags(key):
            return {"range": key in RANGED, "domain": key in PER_DOMAIN and role != "user"}
        out.append({"id": page, "title": title.get(role) or title[""], "intro": intro.get(role, intro[""]), **flags(page),
                    "grafana": GRAFANA.get(page, "") if role == "admin" else "",
                    "tabs": [{"id": t, "title": TABS[page][t], **flags(f"{page}/{t}")} for t in tabs.split() if f"{page}/{t}" not in without]})
    return out


PREVIEW_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; "
               "frame-ancestors 'none'")

MAIL_CSP = PREVIEW_CSP.replace("base-uri", "script-src 'self'; connect-src 'self'; base-uri")

EMAIL_RE = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9.-]+$")
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")

INBOUND = 'service:postfix status:sent "relay=dovecot"'
OUTBOUND = 'service:postfix status:sent -"relay=dovecot"'
QUEUED = 'service:postfix program:"postfix/qmgr" "queue active"'
REJECTED = "service:postfix status:rejected"
SPAM = "service:rspamd action:*"
REASON = ('extract_regexp "(?:reject: [A-Z]+ from [^ ]+: |milter-reject: [A-Z-]+ from [^ ]+: )(?:[0-9]{3} )?'
          '(?:[0-9.]+ )?(?:<[^>]*>: )?(?P<reason>[^;]+)"')


# ---------------------------------------------------------------- query helpers

def q(s):
    """Quotes a string for LogsQL and PromQL, which share Go string escaping."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def rx(s):
    """Escapes a literal for RE2, which both backends use."""
    return re.sub(r"([.+*?()\[\]{}|^$\\])", r"\\\1", s)


def fmt(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


ANSWERS = contextvars.ContextVar("answers", default=None)     # {(url, query): (time, answer)} while reuse() is on
ANSWER_BYTES = 4 * 1024 ** 2


def reuse(store=None):
    """From here on the same question to the logs or metrics is answered from memory for a minute, so that building a page
    or an email again in another language costs almost nothing."""
    ANSWERS.set({} if store is None else store)


def fetch(url, data, timeout):
    kept, key = ANSWERS.get(), (url, data)
    if kept is not None:
        hit = kept.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    if not url.startswith((VL + "/", VM + "/")):
        raise ValueError("not one of the stores")       # the password must not go anywhere else
    # Only to the two stores, checked above.
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    with urllib.request.urlopen(urllib.request.Request(url, data, STORE_LOGIN), timeout=timeout) as resp:  # nosec B310
        out = resp.read()
    if kept is not None and len(out) < ANSWER_BYTES:
        with _cache_lock:
            if len(kept) > 1000:
                kept.clear()
            for k in [k for k, v in kept.items() if time.time() - v[0] >= CACHE_SECONDS]:
                del kept[k]
            kept[key] = (time.time(), out)
    return out


def http_json(url, params, timeout=60):
    return json.loads(fetch(url, urllib.parse.urlencode(params).encode(), timeout))


def num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0
    if math.isnan(f) or math.isinf(f):
        return 0
    return int(f) if f.is_integer() else round(f, 3)


class Window:
    def __init__(self, name):
        span, step = RANGES[name]
        now = time.time()
        self.name, self.step = name, step
        self.end = int(math.ceil(now / step) * step)
        self.start = self.end - span
        self.now = int(now)
        self.points = span // step
        self.filter = f"_time:[{fmt(self.start)}, {fmt(self.end)})"


def logs_rows(win, query, limit=None):
    """Runs a LogsQL query over the window and returns its rows."""
    text = f"{win.filter} {query}"
    data = urllib.parse.urlencode({"query": text, **({"limit": limit} if limit else {})}).encode()
    return [json.loads(line) for line in fetch(f"{VL}/select/logsql/query", data, 90).splitlines() if line.strip()]


def logs_value(win, query):
    """Query must end in a stats pipe producing a field `v`."""
    rows = logs_rows(win, query)
    return num(rows[0].get("v")) if rows else 0


def logs_series(win, query, label=None, names=None):
    """Bucketed counts; query must end in `stats [by (label)] ... v`."""
    res = http_json(f"{VL}/select/logsql/stats_query_range",
                    {"query": query, "start": fmt(win.start), "end": fmt(win.end), "step": f"{win.step}s"}, 90)
    return to_series(win, res, label, names)


# Words of postfix and rspamd that end up on a page.
STATES = Words({"sent": "sent", "rejected": "rejected", "bounced": "bounced", "deferred": "deferred", "expired": "expired",
                "active": "active", "hold": "hold", "incoming": "incoming", "maildrop": "maildrop", "pass": "pass", "fail": "fail"})
ACTIONS = Words({"no action": "delivered", "add header": "moved to junk", "rewrite subject": "moved to junk", "greylist": "delayed",
                 "soft reject": "delayed", "reject": "refused"})


def said(series):
    return [{**x, "name": STATES.get(x["name"], x["name"])} for x in series]


def one_series(win, query, name):
    """A single named series, kept as zeros when empty so paired charts always show both."""
    found = logs_series(win, query, names={"": name})
    return found or [{"name": tr(name), "values": [0] * win.points}]


def prom_series(win, query, label=None, names=None):
    res = http_json(f"{VM}/api/v1/query_range",
                    {"query": query, "start": win.start, "end": win.end - 1, "step": win.step})
    return to_series(win, res, label, names, gaps=True)


def prom_vector(query, at=None):
    params = {"query": query}
    if at:
        params["time"] = at
    res = http_json(f"{VM}/api/v1/query", params)
    return [(r["metric"], num(r["value"][1])) for r in res["data"]["result"]]


def prom_value(query):
    v = prom_vector(query)
    return v[0][1] if v else 0


def to_series(win, res, label, names, gaps=False):
    """gaps: missing samples stay null (no data) instead of counting as zero."""
    out = {}
    for r in res.get("data", {}).get("result", []):
        name = r["metric"].get(label, "") if label else ""
        if names:
            name = tr(names.get(name, name))
        values = out.setdefault(name or tr("(none)"), [None if gaps else 0] * win.points)
        for ts, v in r.get("values", []):
            i = int(round((float(ts) - win.start) / win.step))
            if 0 <= i < win.points:
                values[i] = (values[i] or 0) + num(v)
    series = [{"name": k, "values": v} for k, v in out.items()]
    if names:
        order = [tr(x) for x in names.values()]
        series.sort(key=lambda s: order.index(s["name"]) if s["name"] in order else 99)
    else:
        series.sort(key=lambda s: -sum(v or 0 for v in s["values"]))
    return series


# ---------------------------------------------------------------- scope

class Forbidden(Exception):
    pass


_domains_cache = {"at": 0, "list": []}


def all_domains():
    if time.time() - _domains_cache["at"] > 300:
        doms = sorted({m.get("domain", "").lower() for m, _ in prom_vector("last_over_time(mailcow_domain_active[1h])")} - {""})
        _domains_cache.update(at=time.time(), list=doms)
    return _domains_cache["list"]


class Scope:
    def __init__(self, headers, domain=None):
        self.user = (headers.get("X-Insights-User") or "").strip().lower()
        self.role = (headers.get("X-Insights-Role") or "").strip()
        given = [d.strip().lower() for d in (headers.get("X-Insights-Domains") or "").split(",") if d.strip()]
        if self.role not in MENU or not self.user:
            raise Forbidden("no mailcow session")
        if self.role == "user":
            if not EMAIL_RE.match(self.user):
                raise Forbidden("unexpected username")
            self.allowed = [self.user.split("@", 1)[1]]
        elif self.role == "domainadmin":
            self.allowed = [d for d in given if DOMAIN_RE.match(d)]
            if not self.allowed:
                raise Forbidden("no domains are assigned to this domain administrator")
        else:
            self.allowed = None  # everything
        self.domain = None
        if domain and self.role != "user":
            domain = domain.lower()
            if (self.allowed is not None and domain not in self.allowed) or not DOMAIN_RE.match(domain):
                raise Forbidden("domain outside your scope")
            self.domain = domain

    @property
    def domains(self):
        """Domains to restrict to, or None for no restriction."""
        if self.domain:
            return [self.domain]
        return self.allowed if self.role == "domainadmin" else None

    @property
    def everything(self):
        return self.role == "admin" and not self.domain

    @property
    def personal(self):
        return self.role == "user"

    def selectable_domains(self):
        if self.role == "user":
            return []
        return self.allowed if self.allowed is not None else all_domains()

    def _addr_regex(self):
        if self.personal:
            return "(?i)^" + rx(self.user) + "$"
        doms = self.domains
        return None if doms is None else "(?i)@(" + "|".join(rx(d) for d in doms) + ")$"

    def addr(self, field):
        """LogsQL filter keeping events whose address field is in scope."""
        r = self._addr_regex()
        return f"{field}:~{q(r)}" if r else ""

    def domain_field(self, field):
        doms = [self.user.split("@", 1)[1]] if self.personal else self.domains
        if doms is None:
            return ""
        return f'{field}:~{q("(?i)^(" + "|".join(rx(d) for d in doms) + ")$")}'

    def rcpt(self):
        """rspamd log lines whose envelope recipients include an address in scope."""
        if self.personal:
            r = r"(?i)\brcpts: [^ ]*<" + rx(self.user) + ">"
        elif self.domains is not None:
            r = r"(?i)\brcpts: [^ ]*@(" + "|".join(rx(d) for d in self.domains) + ")>"
        else:
            return ""
        return f"_msg:~{q(r)}"

    def prom(self):
        """PromQL label matchers for the mailcow_* usage metrics."""
        if self.personal:
            return f'mailbox=~{q("(?i)" + rx(self.user))}'
        if self.domains is None:
            return ""
        return f'domain=~{q("(?i)(" + "|".join(rx(d) for d in self.domains) + ")")}'

    def cache_key(self):
        return (self.role, self.user, tuple(self.allowed or ()), self.domain)


# ---------------------------------------------------------------- panels

def stat(label, value, unit=None, hint=None, status=None):
    return {"label": label, "value": value, "unit": unit, "hint": hint, "status": status}


def warn_if(n, level="warning"):
    return level if n else "good"


def table_from(rows, columns, numeric=()):
    out = []
    for r in rows:
        out.append({k: (num(r.get(k)) if k in numeric else r.get(k, "")) for k, _ in columns})
    return {"columns": [{"key": k, "label": label, "numeric": k in numeric} for k, label in columns], "rows": out}


class Builder:
    """Collects panel jobs and runs their queries in parallel."""

    def __init__(self):
        self.sections = []
        self.jobs = []

    def section(self, title=None, note=None, link=None):
        """link: (page and choices, text), shown next to the title: where the related details are. No title: just the panels."""
        self.sections.append({"title": title, "note": note, "panels": [],
                              "link": {"view": link[0], "text": link[1]} if link else None})

    def add(self, size, fn, **meta):
        panel = {"size": size, **meta}
        self.sections[-1]["panels"].append(panel)
        self.jobs.append((panel, fn))

    def run(self, pool):
        def go(job):
            panel, fn = job
            try:
                panel.update(fn())
            except Exception as e:  # one broken panel must not take the view down
                traceback.print_exc()
                panel.update(type=panel.get("type", "error"), error=str(e)[:300])
        list(pool.map(carry(go), self.jobs))
        return [s for s in self.sections if s["panels"]]


def stats_panel(*jobs):
    """Each job is (label, fn, kwargs); the values are fetched in parallel by the caller's thread."""
    def fn():
        with ThreadPoolExecutor(len(jobs)) as pool:
            values = list(pool.map(carry(lambda j: j[1]()), jobs))
        items = []
        for (label, _, kw), value in zip(jobs, values):
            kw = dict(kw)
            status = kw.pop("status_fn", None)
            items.append(stat(label, value, status=status(value) if status else None, **kw))
        return {"type": "stats", "items": items}
    return fn


def L(*parts):
    return " ".join(p for p in parts if p)


# ---------------------------------------------------------------- views

def tab_traffic(s, w, b):
    """Mail in and out."""
    recv = L(INBOUND, s.addr("to"))
    sent = OUTBOUND if s.everything else L(QUEUED, s.addr("from"))
    sent_label = tr("Sent out") if s.everything else tr("Sent")
    sent_hint = (tr("Messages handed to other mail servers.") if s.everything else
                 tr("Messages queued with this address as sender, including mail to other mailboxes here."))
    b.section()
    b.add("full", stats_panel(
        (tr("Received"), lambda: logs_value(w, recv + " | stats count() v"), {"hint": tr("Messages delivered to you.") if s.personal else tr("Messages delivered to your mailboxes.")}),
        (sent_label, lambda: logs_value(w, sent + " | stats count() v"), {"hint": sent_hint}),
    ))
    b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series":
                           one_series(w, recv + " | stats count() v", mark("received")) +
                           one_series(w, sent + " | stats count() v", low(sent_label))},
          title=tr("Messages in and out"))
    sender_field = "from" if s.personal else "sd"
    extract = "" if s.personal else ' | extract_regexp "@(?P<sd>[^@]+)$" from from'
    b.add("half", lambda: {"type": "bars", "items": [
        {"label": r.get(sender_field), "value": num(r.get("v"))} for r in
        logs_rows(w, f'{L(SPAM, s.rcpt())} from:* -action:="reject"{extract} | stats by ({sender_field}) count() v | sort by (v desc) | limit 12')]},
          title=tr("Who sends you the most mail") if s.personal else tr("Top sender domains"), unit="messages",
          note=tr("Envelope senders of messages the spam filter let through."))
    if not s.personal:
        per_domain = not s.domain and (s.everything or len(s.allowed or []) > 1)
        b.add("half" if per_domain else "full", lambda: {"type": "bars", "items": [
            {"label": r.get("to"), "value": num(r.get("v"))} for r in
            logs_rows(w, recv + " | stats by (to) count() v | sort by (v desc) | limit 12")]},
              title=tr("Busiest mailboxes"), unit="messages")
        if per_domain:
            b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series": logs_series(
                w, recv + ' | extract_regexp "@(?P<domain>[^@]+)$" from to | stats by (domain) count() v', "domain")},
                  title=tr("Received per domain"))
    b.add("full", lambda: heatmap_panel(recv + " | stats count() v"), title=tr("When mail arrives"),
          note=tr("Messages received per hour over the last four weeks, in your local time."))


def in_parallel(jobs):
    """{name: fn} -> {name: value}; a value that cannot be read becomes None, so one failing number never hides the rest."""
    def go(item):
        try:
            return item[0], item[1]()
        except Exception:
            traceback.print_exc()
            return item[0], None
    with ThreadPoolExecutor(len(jobs)) as pool:
        return dict(pool.map(carry(go), jobs.items()))


def plural(n, word, words=None):
    return f"{digits(f'{n:,}')} {tr(word if n == 1 else words or word + 's')}"


def held_back(s, seconds):
    """Messages in quarantine that never reached the mailbox, from the last `seconds`."""
    since = time.time() - seconds
    return sum(1 for it in quarantine_in_scope(s) if it["action"] == "reject" and it["created"] >= since)


def mailboxes_over(s, pct):
    sel = s.prom()
    return (f"count(100 * last_over_time(mailcow_mailbox_used_bytes{{{sel}}}[1h]) / "
            f"(last_over_time(mailcow_mailbox_quota_bytes{{{sel}}}[1h]) > 0) >= {pct}) or vector(0)")


def dns_count(s, status):
    return sum(1 for r in dns_rows(s) for c in DNS_CHECKS if (r.get(c) or {}).get("status") == status)


def mailboxes_in_scope(s):
    """Active mailboxes the visitor may know about, from the five-minute export."""
    return [m for m in notify.directory()["mailboxes"] if m["active"] and (
        m["username"] == s.user if s.personal else s.domains is None or m["domain"] in s.domains)]


def worth_a_look(s, seconds):
    """(held messages of the last `seconds`, how many of them are worth a look)"""
    items = quarantine_in_scope(s)
    d = notify.directory()
    why = advice.review(items, lambda a: notify.spam_levels(a, d), notify.quarantine())
    since = time.time() - seconds
    new = [it for it in items if it["action"] == "reject" and it["created"] >= since]
    return len(new), sum(1 for it in new if why.get(it["id"]))


def account_home(role):
    """Where a login sets up its password, two-factor login and passkeys."""
    return {"user": "/user", "domainadmin": "/domainadmin/user", "admin": "/admin/system"}[role]


def safety_steps(s):
    """The signed-in mailbox user's next steps for a safer account; empty for admins."""
    if not s.personal:
        return []
    a = (notify.mailbox(s.user) or {}).get("account")
    guesses = 0
    if a and not advice.protected(a):
        now = time.time()
        try:
            guesses = logs_value(Span(now - 30 * 86400, now), L("service:login", s.addr("user"), "result:failed") + " | stats sum(n) v")
        except Exception:  # only adds a number to the text
            traceback.print_exc()
    return advice.account_steps(a, account_home("user"), guesses)


def attention(s, w, seen=None):
    """Things worth acting on, most serious first; empty when all is well. Home and the mail report both show
    this list: {level, title, detail, view, action}, plus `link` (the tab and choices on that page), `url` (a page outside
    Insights), `tip` (about account safety, which the emails repeat at most once a month) and `page_only` (the report
    has its own words for it). With `seen`, also what was checked and is in order: {"fine": [{text, link}], "unknown":
    some checks gave no answer, so that nobody is told all is well when nothing was looked at}."""
    out = []

    def fine(ok, text, link):
        if seen is not None and ok:
            seen["fine"].append({"text": text, "link": link})

    def add(level, title, detail, view, action, **more):
        out.append({"level": level, "title": title, "detail": detail, "view": view, "action": action, **more})
    boxes = [{**m, "_pct": 100 * m["used"] / m["quota"]} for m in mailboxes_in_scope(s) if m["quota"] > 0]
    if s.personal:
        v = in_parallel({"held": lambda: worth_a_look(s, 7 * 86400), "account": lambda: own_account(s),
                         "pace": lambda: notify.quota_growth([m["username"] for m in boxes])})
        forwards = (v["account"] or ({}, []))[1]
        when = notify.soon(notify.full_in(boxes[0], v["pace"] or {})) if boxes else ""
        summary = notify.storage_summary(s.user) if boxes else None
        free = advice.room(summary)["free"]
        if boxes and boxes[0]["_pct"] >= 80:
            add("critical" if boxes[0]["_pct"] >= 95 else "warning", tr("Your mailbox is {boxes}% full", boxes=fnum(boxes[0]['_pct'], ".0f")),
                (tr("You can free about {free}. ", free=advice.size(free)) if free >= 10 * advice.MIB else "") + (tr("At the current pace it is full in {when}, and then new mail "
                                                               "is refused.", when=when) if when else
                                                                        tr("When it is full, new mail is refused.")),
                "clean", tr("Make room"))
        elif when:
            now = time.time()
            grew = {c: b for c, b in (advice.growth(summary, now - 30 * 86400, now) or {}).items() if c in dict(advice.CATEGORIES) and b > 10 * advice.MIB}
            most = max(grew, key=grew.get) if grew else ""
            add("info", tr("Your mailbox will be full in {when}", when=when), tr("It is {boxes}% full now{categories}.{you}", boxes=fnum(boxes[0]['_pct'], ".0f"), categories=tr(", and {categories} grow the most", categories=low(dict(advice.CATEGORIES)[most])) if most in ("promotions", "updates", "transactions") else "", you=tr(" You can free about {free}.", free=advice.size(free)) if free >= 10 * advice.MIB else ""), "clean", tr("Make room"))
        if forwards:
            add("warning", tr("Your mail is also sent to {forwards}", forwards=", ".join(forwards)), tr("Check that you set this up yourself."),
                "account", tr("Check your account"))
        if seen is not None:
            seen["unknown"] = v["held"] is None or v["account"] is None
        fine(v["account"] is not None and not forwards, tr("Your mail is not forwarded"), "account&tab=safe")
        out.extend(cleanup_items(s, summary, boxes[0]["quota"] if boxes else 0))
        held, look = v["held"] or (0, 0)
        if look:
            add("info", tr("{look} worth a look", look=plural(look, 'held message is', 'held messages are')),
                tr("Held back by the spam filter in the last 7 days.") if held == look else
                tr("The other one held back in the last 7 days is almost certainly spam.") if held - look == 1 else
                tr("The other {held} held back in the last 7 days are almost certainly spam.", held=held - look), "spam", tr("Look"), link="spam&tab=held&show=look")
    else:
        own_fail = L("service:dmarc", s.domain_field("domain")) + " result:fail own_server:yes"
        jobs = {"dns": lambda: [(r["domain"], c) for r in dns_rows(s) for c in DNS_CHECKS if (r.get(c) or {}).get("status") == "problem"],
                "pace": lambda: notify.quota_growth([m["username"] for m in boxes if m["_pct"] < 80]),
                "own": lambda: logs_value(w, own_fail + " | stats sum(n) v"),
                "listed": lambda: prom_value("count(last_over_time(mailcow_dnsbl_listed[15m]) == 1) or vector(0)"),
                # How many services were reported lately: none means that nothing was checked, not that all is well.
                "services": lambda: prom_value('count(last_over_time(mailcow_container_running{stack!=""}[15m])) or vector(0)')}
        if s.everything:
            jobs.update(queue=lambda: prom_value("sum(last_over_time(mailcow_postfix_queue_messages[15m]))"),
                        stopped=lambda: prom_value('count(last_over_time(mailcow_container_running{stack!=""}[15m]) == 0) or vector(0)'),
                        disk=lambda: prom_value('100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})'),
                        cert=lambda: prom_vector("min(last_over_time(mailcow_tls_cert_expiry_timestamp_seconds[1h])) - time()"))
        v = in_parallel(jobs)
        fresh = bool(v["services"])
        if seen is not None:
            seen["unknown"] = not fresh or any(x is None for x in v.values())
        if v.get("stopped"):
            add("critical", tr("{services} stopped", services=plural(v["stopped"], "service")), tr("Parts of the mail server may not work."), "server", tr("See services"), about="services", link="server&tab=services")
        if v["listed"]:
            add("critical", tr("The server is on {listed}", listed=plural(v['listed'], 'spam blocklist')), tr("Other servers may refuse its mail."),
                "server" if s.role == "admin" else "domains", tr("See blocklists"), about="blocklists")
        if (v.get("queue") or 0) > 20:
            add("critical" if v["queue"] > 100 else "warning", tr("{queue} waiting in the mail queue", queue=plural(int(v['queue']), 'message')),
                tr("Outgoing mail may be stuck."), "server", tr("See the server"), about="mail queue")
        if (v.get("disk") or 0) > 85:
            add("critical" if v["disk"] > 95 else "warning", tr("The server's disk is {disk}% full", disk=fnum(v['disk'], ".0f")),
                tr("Mail stops when it is full."), "server", tr("See the server"), about="disk space", link="server&tab=load")
        if v.get("cert") and v["cert"][0][1] < 21 * 86400:
            add("critical" if v["cert"][0][1] < 7 * 86400 else "warning",
                tr("The certificate expires in {cert}", cert=plural(max(0, int(v['cert'][0][1] // 86400)), 'day')), tr("It should have been renewed by now."),
                "server", tr("Check"), about="certificate")
        if s.everything:
            fine(fresh and v.get("queue") is not None and v["queue"] <= 20, tr("Mail queue: {n}", n=plural(int(v.get("queue") or 0), "message")), "server&tab=status")
            fine(v.get("cert") and v["cert"][0][1] >= 21 * 86400, tr("Certificate: {days} left", days=plural(int(v["cert"][0][1] // 86400) if v.get("cert") else 0, "day")), "server&tab=status")
            fine(fresh and v.get("stopped") == 0, tr("{n} of {all} services running", n=int(v["services"] or 0), all=int(v["services"] or 0)), "server&tab=services")
            fine(v.get("disk") and v["disk"] <= 85, tr("Disk {used}% used", used=fnum(v.get("disk") or 0, ".0f")), "server&tab=load")
        if s.role == "admin":
            ver = notify.versions()
            if ver.get("latest") and ver["behind"]:
                add("warning" if ver["security"] else "info", tr("Security update for mailcow: {latest}", latest=ver["latest"]) if ver["security"] else
                    tr("New version of mailcow: {latest}", latest=ver["latest"]), tr("This server has {installed}. Read the notes before you update.", installed=ver["installed"]),
                    "server", tr("Release notes"), url=ver["url"])
            fine(ver.get("latest") and not ver["behind"] and ver["fresh"], tr("mailcow {version} is the newest", version=ver["installed"]), "server&tab=status")
            if ver["insights"]:
                add("info", tr("New version of Insights: {latest}", latest=ver["insights"]), tr("Run ./update.sh in /opt/mailcow-insights on the server."), "server", tr("See the server"), link="server&tab=status")
        fine(fresh and v["listed"] == 0, tr("On no blocklists"), "server&tab=status" if s.role == "admin" else "domains&tab=all")
        fine(boxes and all(m["_pct"] < 80 for m in boxes), tr("No mailbox is nearly full"), "mailboxes&tab=all")
        fine(fresh and v["dns"] == [], tr("DNS records are in order"), "domains&tab=all")
        for level, some, what in (("critical", [m for m in boxes if m["_pct"] >= 95], tr("over 95% full")),
                                  ("warning", [m for m in boxes if 80 <= m["_pct"] < 95], tr("between 80% and 95% full"))):
            if not some:
                continue
            free = sum(advice.room(notify.storage_summary(m["username"]))["free"] for m in some)
            one = some[0]
            add(level, tr("{one} is {one2}% full", one=one['username'], one2=fnum(one['_pct'], ".0f")) if len(some) == 1 else tr("{some} mailboxes are {what}", some=len(some), what=what),
                (tr("Full mailboxes refuse new mail. ") if level == "critical" else "") +
                (tr("About {free} can be cleaned up.", free=advice.size(free)) if free >= 10 * advice.MIB else tr("There is little to clean up.")),
                "mailboxes", tr("See mailboxes"), link="mailboxes&show=full")
        filling = sorted((d, m["username"], m["_pct"]) for m in boxes if m["_pct"] < 80
                         for d in [notify.full_in(m, v["pace"] or {})] if notify.soon(d))
        if filling:
            add("info", tr("{filling} will be full in {soon}", filling=filling[0][1], soon=notify.soon(filling[0][0])) if len(filling) == 1 else
                tr("{filling} more mailboxes will be full within {ahead} months", filling=len(filling), ahead=notify.AHEAD // 30),
                tr("It is {filling}% full now.", filling=fnum(filling[0][2], ".0f")) if len(filling) == 1 else
                tr("First {filling} in {soon}, then {filling2} in {soon2}.", filling=filling[0][1], soon=notify.soon(filling[0][0]), filling2=filling[1][1], soon2=notify.soon(filling[1][0])), "mailboxes", tr("See mailboxes"))
        if v["dns"]:
            names = [f"{d}: {c}" for d, c in v["dns"]]
            add("critical", tr("{names} missing or wrong", names=plural(len(names), 'DNS record is', 'DNS records are')),
                ", ".join(names[:3]) + (tr(" and {names} more", names=len(names) - 3) if len(names) > 3 else ""), "domains", tr("See what to fix"), about="DNS records", link="domains&show=fix")
        if v["own"]:
            add("warning", tr("{own} sent from this server failed DMARC", own=plural(int(v['own']), 'message')), tr("Other servers may treat them as spam."),
                "domains", tr("See causes and fixes"), link="domains&tab=why")
        mine, bare, old = advice.account_summary(mailboxes_in_scope(s))
        aged = tr("{old} not been changed for a long time.", old=plural(len(old), 'password has', 'passwords have'))
        if bare:
            add("warning", tr("{bare} of {mine} only a password", bare=len(bare), mine=plural(len(mine), 'mailbox has', 'mailboxes have')),
                tr("No two-factor login or passkey.{aged}", aged=" " + aged if old else ""), "mailboxes", tr("See who"), tip=True, link="mailboxes&show=pw")
        elif old:
            add("info", aged.rstrip("."), tr("Over 3 months, or over a year with two-factor login or a passkey."), "mailboxes", tr("See who"), tip=True, link="mailboxes&show=aged")
        else:
            fine(mine, tr("Every mailbox is well protected"), "mailboxes&tab=all")
        me = next((a for a in notify.directory()["admins"] if a["username"] == s.user), None)
        if me and "tfa" in me and not advice.protected(me):
            add("info", tr("Your admin account has no two-factor login or passkey"), tr("It can change every mailbox you manage."),
                "home", tr("Set up"), tip=True, url=account_home(s.role))
    order = {"critical": 0, "warning": 1, "info": 2}
    return sorted(out, key=lambda x: order[x["level"]])


def cleanup_items(s, summary, quota):
    """What regular cleanup has to say on Home: the question that is open, a run that stopped to ask, or, for
    someone who does not use it, what it would do, if that makes a real difference."""
    opts = cleanup.choice(STORE, s.user)
    out = [{"level": "warning", "title": tr("An automatic cleanup waits for you"), "detail": known(j["message"]), "view": "clean", "action": tr("Look"),
            "link": "clean&tab=log"} for j in cleanup.jobs(s.user) if j["status"] == "asks"][:1]
    p = cleanup.proposal(STORE, s.user)
    if p:
        messages, size = cleanup.total(p["cats"])
        out.append({"level": "info", "title": tr("{messages} can go", messages=plural(messages, 'old message')), "detail": tr("From your regular cleanup. Nothing moves until you say so, "
                                                               "and it frees {value} once Trash is emptied.", value=advice.size(size)), "view": "clean", "action": tr("Review"), "url": cleanup.review_path(STORE, s.user, p)})
    old = ((summary or {}).get("olderThan") or {}).get("180") or {}
    size = sum((old.get(c) or {}).get("bytes", 0) for c in ("promotions", "social"))
    if not opts["on"] and "cleanup" in STORE.config()["allow"].get("user", []) and size >= max(200 * advice.MIB, 0.05 * quota):
        out.append({"level": "info", "title": tr("Old promotions and social mail take up {value}", value=advice.size(size)), "view": "clean", "action": tr("Set it up"),
                    "detail": tr("Insights can clean up regularly: it asks you first, or does it by itself."), "link": "clean&tab=auto", "page_only": True})
    return out


OK_TEXT = Words({"tfa": "Two-factor login is on", "passkey": "Passkey added", "recovery": "Recovery address added"})


def home_todo(s, w):
    """What needs the visitor, most serious first, and what was looked at and is fine. For mailbox users the steps to a
    safer account are part of the same list."""
    seen = {"fine": [], "unknown": False}
    items = attention(s, w, seen)
    protected = advice.protected((notify.mailbox(s.user) or {}).get("account") or {}) if s.personal else False
    for step in safety_steps(s):
        if step["done"]:
            seen["fine"].append({"text": OK_TEXT.get(step["key"], step["title"]), "link": "account&tab=safe"})
        else:
            items.append({"level": "warning" if not protected and step["key"] in ("tfa", "password") else "info", "title": step["todo"],
                          "detail": step["detail"] + ".", "view": "account", "action": step["action"], "url": step["url"]})
    order = {"critical": 0, "warning": 1, "info": 2}
    return {"todo": sorted(items, key=lambda x: order[x["level"]]), **seen}


def home_size(s):
    """How full the visitor's own mailbox is, and when it will be full."""
    box = next((m for m in mailboxes_in_scope(s)), None)
    if not box:
        return None
    try:
        when = notify.soon(notify.full_in(box, notify.quota_growth([box["username"]]) or {})) if box["quota"] else ""
    except Exception:  # only adds a sentence
        traceback.print_exc()
        when = ""
    return {"used": box["used"], "quota": box["quota"], "messages": box["messages"], "when": when}


def home_numbers(s, w):
    """The figures at the bottom of Home, each with its own chart and the page with more about it."""
    sent = OUTBOUND if s.everything else L(QUEUED, s.addr("from"))
    parts = [
        ("received", tr("Received"), L(INBOUND, s.addr("to")) + " | stats count() v", "clean&tab=browse" if s.personal else "flow&tab=traffic"),
        ("sent", tr("Sent out") if s.everything else tr("Sent"), sent + " | stats count() v", "" if s.personal else "flow&tab=delivery" if s.everything else "flow&tab=traffic"),
        ("spam", tr("Spam caught"), L(inbound_spam(s), SPAM_ACTIONS) + " | stats count() v", "spam&tab=filter"),
        ("failed", tr("Failed sign-ins"), L("service:login", s.addr("user"), "result:failed") + " | stats sum(n) v", "account&tab=tries" if s.personal else "signins&tab=tries"),
    ]
    got = in_parallel({key: (lambda query=query: logs_series(w, query, names={"": "v"})) for key, _, query, _ in parts})
    out = []
    for key, label, _, link in parts:
        found = got[key]
        values = None if found is None else found[0]["values"] if found else [0] * w.points
        out.append({"id": key, "label": label, "values": values, "value": None if values is None else sum(v or 0 for v in values), "link": link})
    return out


def tab_home(s, w, b):
    b.section()
    b.add("full", lambda: {"type": "home", **home_todo(s, w)}, type="home")
    if s.personal:
        b.add("full", lambda: {"type": "size", "box": home_size(s)}, type="size")
    b.add("full", lambda: {"type": "numbers", "items": home_numbers(s, w)}, type="numbers")


def mailbox_history(w, mailbox):
    sel = f'mailbox=~{q("(?i)" + rx(mailbox))}'
    return (prom_series(w, f"max(max_over_time(mailcow_mailbox_used_bytes{{{sel}}}[{w.step}s]))", names={"": "used"}) +
            prom_series(w, f"max(max_over_time(mailcow_mailbox_quota_bytes{{{sel}}}[{w.step}s]) > 0)", names={"": "quota"}))


def quota_panel(s):
    sel = s.prom()
    used = prom_value(f"last_over_time(mailcow_mailbox_used_bytes{{{sel}}}[1h])")
    quota = prom_value(f"last_over_time(mailcow_mailbox_quota_bytes{{{sel}}}[1h])")
    msgs = prom_value(f"last_over_time(mailcow_mailbox_messages{{{sel}}}[1h])")
    return {"type": "quota", "used": used, "quota": quota, "messages": msgs}


def tab_signins(s, w, b):
    """Who signed in, from where."""
    ok = L("service:login", s.addr("user"), "result:success")
    b.section()
    b.add("full", stats_panel(
        (tr("Successful sign-ins"), lambda: logs_value(w, ok + " | stats sum(n) v"), {}),
        (tr("Sign-ins from abroad"), lambda: logs_value(w, f"{ok} country:!{HOME_COUNTRY} | stats sum(n) v"),
         {"hint": tr("Judged by where the network is registered, so phone carriers, VPNs and mail apps that sync from their "
                     "own servers show up here too."),
          "status_fn": lambda v: "warning" if v else "good"}),
    ))
    b.add("full", lambda: {"type": "timeseries", "kind": "bars", "series":
                           one_series(w, ok + " | stats sum(n) v", "successful")},
          title=tr("Sign-ins over time"))
    succ_cols = ([] if s.personal else [("user", tr("Mailbox"))]) + [
        ("client_ip", tr("Address")), ("country", tr("Country")), ("as_name", tr("Network")), ("source", tr("Protocol")),
        ("n", tr("Sign-ins")), ("last", tr("Last seen"))]
    by = ", ".join(([] if s.personal else ["user"]) + ["client_ip", "country", "as_name", "source"])
    b.add("full", lambda: {"type": "table", "drill": None if s.personal else "user", **table_from(
        logs_rows(w, f"{ok} | stats by ({by}) sum(n) n, max(_time) last | sort by (last desc) | limit 40"),
        succ_cols, numeric={"n"})},
          title=tr("Where you signed in from") if s.personal else tr("Successful sign-ins"),
          note=tr("If you see a country or network you do not recognise, change your password and app passwords.") if s.personal else None)


def tab_attacks(s, w, b):
    """Who tried to sign in and did not get in."""
    bad = L("service:login", s.addr("user"), "result:failed")
    attacks = [
        (tr("Failed attempts"), lambda: logs_value(w, bad + " | stats sum(n) v"),
         {"hint": tr("Wrong password or unknown account.") if s.everything else tr("Wrong password for an existing address, usually "
                                                               "password-guessing bots.")}),
        (tr("Attacking IPs"), lambda: logs_value(w, bad + " | stats count_uniq(client_ip) v"), {}),
    ]
    if s.everything:
        attacks.append((tr("IPs banned"), lambda: logs_value(w, 'service:netfilter "Banning" | stats count() v'),
                        {"hint": tr("Temporary bans applied by {site} after repeated failures.", site=site())}))
        attacks.append((tr("Attacks on real mailboxes"), lambda: logs_value(w, bad + " known_user:yes | stats sum(n) v"),
                        {"hint": tr("Failed logins using the exact address of a mailbox. Includes people mistyping their "
                                    "password."),
                         "status_fn": lambda v: "warning" if v else "good"}))
    b.section(None, tr("Failed sign-ins, mostly bots trying common passwords against many addresses."))
    b.add("full", stats_panel(*attacks))
    b.add("full", lambda: {"type": "timeseries", "kind": "bars", "series": one_series(w, bad + " | stats sum(n) v", "failed")},
          title=tr("Failed attempts over time"))
    b.add("full", lambda: {"type": "table", **table_from(
        logs_rows(w, f"{bad} | stats by (client_ip, country, as_name) sum(n) n, max(_time) last | sort by (n desc) | limit 25"),
        [("client_ip", "IP"), ("country", tr("Country")), ("as_name", tr("Network")), ("n", tr("Attempts")), ("last", tr("Last attempt"))], numeric={"n"})},
          title=tr("Who is trying to get in"))
    b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series":
                           logs_series(w, bad + " | stats by (source) sum(n) v", "source")},
          title=tr("Failed attempts by protocol"))
    b.add("half", lambda: {"type": "bars", "items": [
        {"label": r.get("country"), "cc": r.get("country"), "value": num(r.get("v"))} for r in
        logs_rows(w, f"{bad} | stats by (country) sum(n) v | sort by (v desc) | limit 12")]},
          title=tr("Failed attempts by country"), unit="attempts")
    if not s.personal:
        b.add("half", lambda: {"type": "table", **table_from(
            logs_rows(w, f"{bad} | stats by (user, known_user) sum(n) n | sort by (n desc) | limit 25"),
            [("user", tr("Username tried")), ("known_user", tr("Real mailbox")), ("n", tr("Attempts"))], numeric={"n"})},
              title=tr("Accounts being targeted"))
        b.add("half", lambda: {"type": "table", **table_from(
            logs_rows(w, f"{bad} | stats by (as_name, asn, country) sum(n) n | sort by (n desc) | limit 15"),
            [("as_name", tr("Network")), ("asn", "ASN"), ("country", tr("Country")), ("n", tr("Attempts"))], numeric={"n"})},
              title=tr("Attacking networks"))


# ---------------------------------------------------------------- fail2ban

# netfilter "matched rule" messages -> label; named groups pick out the account and protocol.
RULE_LABELS = [
    (re.compile(r"Login failed for user (?P<acct>\S+) with service (?P<proto>\w*)"), "Failed login", ""),
    (re.compile(r"SASL \w+ authentication failed"), "Failed login", "smtp"),
    (re.compile(r"SOGo\w* Login from .* for user (?P<acct>\S+)"), "Failed webmail login", ""),
    (re.compile(r"mailcow UI: Invalid password for (?P<acct>\S+)"), "Wrong {site} admin password", ""),
    (re.compile(r"GET /SOGo/.* 403"), "Webmail access denied", ""),
    (re.compile(r"Rspamd UI: Invalid password"), "Wrong Rspamd UI password", ""),
]
MATCHED = 'service:netfilter "matched rule id"'
MATCHED_WHAT = '| extract_regexp "matched rule id \\\\d+ \\\\((?P<what>.*)\\\\)$"'


def read_bans():
    try:
        with open(BANS_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    data["stale"] = time.time() - data.get("at", 0) > 120
    return data


def parse_net(text):
    try:
        return ipaddress.ip_network(text, strict=False)
    except ValueError:
        return None


def net_filter(nets):
    """LogsQL filter for client_ip inside any of the networks. IPv4 ranges match exactly; IPv6 networks (mailcow
    bans IPv6 attackers as a /64 by default) are narrowed by their first group, and callers check membership."""
    parts = []
    for n in nets:
        if n.version == 4:
            parts.append(f'client_ip:ipv4_range({q(str(n))})')
        elif n.prefixlen == 128:
            parts.append(f'client_ip:={q(str(n.network_address))}')
        else:
            first = n.network_address.exploded.split(":")[0].lstrip("0") or "0"
            parts.append(f'client_ip:{q(first + ":")}*')
    return "(" + " OR ".join(parts) + ")" if parts else None


def site():
    """The server's name as users know it: MAILCOW_HOSTNAME from mailcow.conf, via the once-a-minute export."""
    try:
        return notify.directory().get("hostname") or tr("the mail server")
    except Exception:
        return tr("the mail server")


def describe(what):
    """Turns a netfilter rule match into (label, account, protocol)."""
    for regex, label, proto in RULE_LABELS:
        m = regex.search(what or "")
        if m:
            g = m.groupdict()
            return tr(label, site=site()), (g.get("acct") or "").lower(), g.get("proto") or proto
    text = re.sub(r"\S*\[[0-9a-fA-F.:]+\]:?\s*", "", what or "").strip()
    return (text or tr("unknown"))[:80], "", ""


def in_scope_account(s, account):
    if s.everything:
        return True
    r = s._addr_regex()
    return bool(account and r and re.search(r, account))


def ban_reasons(s, nets, window):
    """Per network: attempt summary and accounts tried, limited to the visitor's scope."""
    filt = net_filter(nets)
    out = {str(n): {"n": 0, "other": 0, "kinds": {}, "accounts": {}} for n in nets}
    if not filt:
        return out
    rows = logs_rows(window, f"{MATCHED} {filt} {MATCHED_WHAT} | stats by (client_ip, what) count() n | limit 5000")
    for r in rows:
        ip = parse_net(r.get("client_ip", ""))
        if ip is None:
            continue
        net = next((n for n in nets if ip.network_address in n), None)
        if net is None:
            continue
        label, account, proto = describe(r.get("what", ""))
        n = num(r.get("n"))
        entry = out[str(net)]
        if not in_scope_account(s, account):
            entry["other"] += n
            continue
        entry["n"] += n
        kind = label + (f" ({proto})" if proto else "")
        entry["kinds"][kind] = entry["kinds"].get(kind, 0) + n
        if account:
            entry["accounts"][account] = entry["accounts"].get(account, 0) + n
    # Postfix's own lines do not name the account; the enriched login records do.
    for r in logs_rows(window, L(f"service:login result:failed {filt}", s.addr("user")) +
                       " | stats by (client_ip, user) sum(n) n | limit 5000"):
        ip = parse_net(r.get("client_ip", ""))
        net = next((n for n in nets if ip and ip.network_address in n), None)
        account = (r.get("user") or "").lower()
        if net is None or not account or not in_scope_account(s, account):
            continue
        entry = out[str(net)]
        entry["accounts"][account] = max(entry["accounts"].get(account, 0), num(r.get("n")))
    return out


def geo(window, nets):
    filt = net_filter(nets)
    found = {}
    if not filt:
        return found
    for r in logs_rows(window, f"service:login {filt} | stats by (client_ip, country, as_name) count() n | sort by (n desc) | limit 2000"):
        ip = parse_net(r.get("client_ip", ""))
        net = next((n for n in nets if ip and ip.network_address in n), None)
        if net is not None and str(net) not in found:
            found[str(net)] = (r.get("country", ""), r.get("as_name", ""))
    return found


class Span:
    """A custom time window with the same interface as Window for logs_rows."""

    def __init__(self, start, end):
        self.start, self.end = int(start), int(end)
        self.filter = f"_time:[{fmt(self.start)}, {fmt(self.end)})"


def summarize(entry):
    kinds = sorted(entry["kinds"].items(), key=lambda kv: -kv[1])
    text = ", ".join(f"{k} ×{v}" for k, v in kinds[:3])
    if entry["other"]:
        text += tr("{text}{entry} other attempts", text=", " if text else "", entry=entry['other'])
    accounts = sorted(entry["accounts"].items(), key=lambda kv: -kv[1])
    return text or tr("not found in the logs"), ", ".join(a for a, _ in accounts[:4]) + (f" +{len(accounts) - 4}" if len(accounts) > 4 else "")


def tab_blocked(s, w, b):
    """Networks shut out by fail2ban."""
    state = read_bans()
    opts = (state or {}).get("options", {})
    note = None
    if opts:
        note = (tr("{site} bans a network after {opts} failed attempts within {opts2} minutes, for {opts3} minutes{rising}. "
                   "Most password-guessing bots spread their attempts over many addresses, so few of them are ever banned.", site=site(), opts=opts.get('max_attempts'), opts2=round(opts.get('retry_window', 0) / 60), opts3=round(opts.get('ban_time', 0) / 60), rising=tr(", rising with each repeat ban up to {opts} minutes", opts=round(opts.get('max_ban_time', 0) / 60)) if opts.get("ban_time_increment") else ""))
        if not s.everything:
            note += tr(" Only bans involving accounts in your domains are shown.")
    b.section(None, note)

    if state is None:
        b.add("full", lambda: {"type": "error", "error": tr("ban data unavailable")}, title=tr("Currently banned"))
        return
    now = time.time()
    lookback = Span(now - max(int(opts.get("max_ban_time", 10000)), 3600) - int(opts.get("retry_window", 600)) - 600, now + 60)

    def current():
        active = {k: v for k, v in state.get("active", {}).items() if v is None or v > now - 60}
        nets = [n for n in (parse_net(k) for k in active) if n is not None][:200]
        reasons = ban_reasons(s, nets, lookback)
        places = geo(Span(now - 30 * 86400, now + 60), nets)
        starts = {}
        for r in logs_rows(lookback, 'service:netfilter "Banning" | extract "Banning <net> for <mins> minutes" | sort by (_time desc) | limit 2000'):
            starts.setdefault(r.get("net"), (r.get("_time"), num(r.get("mins"))))
        rows = []
        for n in nets:
            key = str(n)
            e = reasons[key]
            if not s.everything and not (e["n"] or e["accounts"]):
                continue
            why, accounts = summarize(e)
            country, owner = places.get(key, ("", ""))
            started, mins = starts.get(key, ("", None))
            rows.append({"net": key, "country": country, "as_name": owner, "why": why, "accounts": accounts,
                         "last": started, "mins": mins, "until": active[key],
                         "status": "unban requested" if key in state.get("queued_unban", []) else "banned"})
        rows.sort(key=lambda r: -(r["until"] or 0))
        deny = []
        if s.everything:
            for k, since in sorted(state.get("denylist", {}).items(), key=lambda kv: -(kv[1] or 0)):
                deny.append({"net": k, "since": since})
        return rows, deny

    def current_panel():
        rows, _ = current_cache()
        return {"type": "table", "rows": rows, "empty": tr("Nobody is banned right now."), "columns": [
            {"key": "net", "label": tr("Network")}, {"key": "status", "label": tr("Status")}, {"key": "until", "label": tr("Lifted"), "unit": "until"},
            {"key": "last", "label": tr("Banned")}, {"key": "mins", "label": tr("Length"), "numeric": True, "unit": "minutes"},
            {"key": "why", "label": tr("Why")}, {"key": "accounts", "label": tr("Accounts tried")},
            {"key": "country", "label": tr("Country")}, {"key": "as_name", "label": tr("Owner")}]}

    memo = {}
    lock = threading.Lock()

    def current_cache():
        with lock:
            if "v" not in memo:
                memo["v"] = current()
            return memo["v"]

    banning = 'service:netfilter "Banning" | extract "Banning <net> for <mins> minutes"'

    def recent():
        rows = logs_rows(w, f"{banning} | sort by (_time desc) | limit 300")
        nets = [n for n in (parse_net(r.get("net", "")) for r in rows) if n is not None]
        uniq = list({str(n): n for n in nets}.values())
        reasons = ban_reasons(s, uniq, Span(w.start - 3600, w.end))
        places = geo(Span(w.start - 86400, w.end), uniq)
        out = []
        for r in rows:
            key = r.get("net", "")
            e = reasons.get(key)
            if e is None or (not s.everything and not (e["n"] or e["accounts"])):
                continue
            why, accounts = summarize(e)
            country, owner = places.get(key, ("", ""))
            out.append({"last": r.get("_time"), "net": key, "mins": num(r.get("mins")), "country": country,
                        "as_name": owner, "why": why, "accounts": accounts})
        return out

    tiles = [
        (tr("Banned right now"), lambda: len(current_cache()[0]),
         {"status_fn": lambda v: "warning" if v else "good", "hint": tr("Networks currently blocked from all mail services.")}),
        (tr("Bans in this period"), lambda: len(recent_cache()), {}),
    ]
    if s.everything:
        tiles.append((tr("Denylisted networks"), lambda: len(state.get("denylist", {})),
                      {"hint": tr("Permanently blocked in the fail2ban settings of {site}.", site=site())}))
    rmemo = {}
    rlock = threading.Lock()

    def recent_cache():
        with rlock:
            if "v" not in rmemo:
                rmemo["v"] = recent()
            return rmemo["v"]

    b.add("full", stats_panel(*tiles))
    b.add("full", current_panel, title=tr("Currently banned"),
          note=(tr("Ban data is more than two minutes old.") if state.get("stale") else None))
    b.add("full", lambda: {"type": "table", "rows": recent_cache(), "empty": tr("No bans in this period."), "columns": [
        {"key": "last", "label": tr("Banned")}, {"key": "net", "label": tr("Network")}, {"key": "country", "label": tr("Country")},
        {"key": "why", "label": tr("Why")}, {"key": "accounts", "label": tr("Accounts tried")},
        {"key": "mins", "label": tr("Length"), "numeric": True, "unit": "minutes"}]}, title=tr("Recent bans"))
    if s.everything:
        b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series": one_series(w, f"{banning} | stats count() v", "bans")},
              title=tr("Bans over time"))
        b.add("half", lambda: {"type": "table", "rows": current_cache()[1], "empty": tr("The denylist is empty."), "columns": [
            {"key": "net", "label": tr("Network")}, {"key": "since", "label": tr("Active since"), "unit": "since"}]},
              title=tr("Denylist"))


def box_rows(s):
    """One row per mailbox with everything the Mailboxes page shows: space, protection, last use, regular cleanup, held
    mail and where its mail is sent on to; and all aliases that forward outside."""
    rows, forwards = hygiene_rows(s)
    use = {r["mailbox"].lower(): r for r in rows}
    held, onward = {}, {}
    for it in quarantine_in_scope(s):
        if it["action"] == "reject":
            held[it["rcpt"].lower()] = held.get(it["rcpt"].lower(), 0) + 1
    for f in forwards:
        onward.setdefault((f["address"] or "").lower(), []).append(f["target"])
    boxes, cfg, saved, out = mailboxes_in_scope(s), STORE.config(), STORE.all_prefs(), []
    _, bare, old = advice.account_summary(boxes)
    bare, old = {m["username"] for m in bare}, {m["username"] for m in old}
    for m in boxes:
        name, a, r = m["username"], m.get("account") or {}, use.get(m["username"], {})
        local, tidy = a.get("local"), ""
        mode = notify.effective(name, "user", cfg, saved.get(name))["cleanup"]
        if mode["on"]:
            size = cleanup.moved(name, time.time() - 31 * 86400)[1]
            tidy = (tr("Automatic") if mode["mode"] == "auto" else tr("Asks first")) + (tr(", {value} in the last month", value=advice.size(size)) if size else "")
        out.append({"mailbox": name, "domain": m["domain"], "used": m["used"], "quota": m["quota"], "messages": m["messages"],
                    "pct": round(100 * m["used"] / m["quota"], 1) if m["quota"] else None, "last": r.get("last"), "apps": r.get("apps") or 0,
                    "tfa": bool(a.get("tfa") or r.get("tfa")), "passkey": bool(a.get("passkey")), "local": bool(local), "bare": name in bare, "aged": name in old,
                    "password": a.get("password") or None if local else None, "recovery": bool(a.get("recovery")) if local else None,
                    "held": held.get(name, 0), "cleanup": tidy, "forwards": onward.get(name, [])})
    out.sort(key=lambda r: -(r["pct"] if r["pct"] is not None else -1))
    return out, forwards


def tab_boxes(s, w, b):
    memo, lock = {}, threading.Lock()

    def data():
        with lock:
            if "v" not in memo:
                memo["v"] = box_rows(s)
            return memo["v"]
    b.section()
    b.add("full", lambda: {"type": "boxes", "rows": data()[0]}, type="boxes")
    b.add("full", lambda: {"type": "table", "rows": data()[1], "empty": tr("No aliases forward outside this server."),
                           "columns": [{"key": "address", "label": tr("Alias")}, {"key": "target", "label": tr("Forwards to")}]},
          title=tr("Forwarding to other servers"), note=tr("Aliases that send mail on to addresses on other servers. Check that each one is intended."))


def box_detail(s, box):
    """Everything about one mailbox, for the panel that opens from a list. The caller has checked the scope."""
    row = next((r for r in box_rows(s)[0] if r["mailbox"] == box), None)
    if not row:
        return None
    month = Span(time.time() - 30 * 86400, time.time())
    base = f'service:login user:~{q("(?i)^" + rx(box) + "$")}'
    v = in_parallel({
        "from": lambda: logs_rows(month, f"{base} result:success | stats by (country, as_name, source) sum(n) n, max(_time) last | sort by (last desc) | limit 8"),
        "failed": lambda: logs_value(month, f"{base} result:failed | stats sum(n) v"),
        "pace": lambda: notify.soon(notify.full_in(notify.mailbox(box), notify.quota_growth([box]) or {})) if row["quota"] else ""})
    row["signins"] = None if v["from"] is None else [{"country": r.get("country", ""), "network": r.get("as_name", ""), "with": r.get("source", ""),
                                                      "n": num(r.get("n")), "last": r.get("last", "")} for r in v["from"]]
    row.update(failed=v["failed"], when=v["pace"] or "")
    return row


def tab_growth(s, w, b):
    sel = s.prom()
    used = f"last_over_time(mailcow_mailbox_used_bytes{{{sel}}}[1h])"
    quota = f"last_over_time(mailcow_mailbox_quota_bytes{{{sel}}}[1h])"
    pct = f"100 * {used} / ({quota} > 0)"
    hw = w

    def top_usage():
        top = sorted(prom_vector(f"({pct})"), key=lambda mv: -mv[1])[:8]
        if not top:
            return {"type": "timeseries", "kind": "lines", "unit": "percent", "series": []}
        names = "|".join(rx(m.get("mailbox", "")) for m, _ in top)
        msel = f'mailbox=~{q("(?i)(" + names + ")")}'
        return with_window(hw, {"type": "timeseries", "kind": "lines", "unit": "percent", "series": prom_series(
            hw, f"100 * max by (mailbox) (max_over_time(mailcow_mailbox_used_bytes{{{msel}}}[{hw.step}s])) / "
                f"(max by (mailbox) (max_over_time(mailcow_mailbox_quota_bytes{{{msel}}}[{hw.step}s])) > 0)", "mailbox")})
    b.section(None, tr("Storage over the selected range. Pick 90 days or more to see mailboxes closing in on their quota."))
    b.add("full", top_usage, title=tr("Quota usage over time"),
          note=tr("The eight fullest mailboxes right now. Tap a mailbox in the table for its own history."))
    b.add("half", lambda: with_window(hw, {"type": "timeseries", "kind": "lines", "unit": "percent", "series": prom_series(
        hw, f"100 * sum by (domain) (max_over_time(mailcow_mailbox_used_bytes{{{sel}}}[{hw.step}s])) / "
            f"(max by (domain) (max_over_time(mailcow_domain_quota_bytes{{{sel}}}[{hw.step}s])) > 0)", "domain")}),
          title=tr("Domain quota usage over time"), note=tr("Storage of all mailboxes against the domain's total quota. Domains "
                                                        "without a total quota are left out."))
    b.add("half", lambda: with_window(hw, {"type": "timeseries", "kind": "area", "unit": "bytes", "series":
                           prom_series(hw, f"sum by (domain) (max_over_time(mailcow_mailbox_used_bytes{{{sel}}}[{hw.step}s]))", "domain")}),
          title=tr("Storage per domain"))
    b.add("full", lambda: with_window(hw, {"type": "timeseries", "kind": "lines", "unit": "bytes", "series":
                           prom_series(hw, f"topk(8, max by (mailbox) (max_over_time(mailcow_mailbox_used_bytes{{{sel}}}[{hw.step}s])))", "mailbox")}),
          title=tr("Largest mailboxes over time"))


# ---------------------------------------------------------------- DMARC diagnosis

DIAG_STATUS_ORDER = {"needs fixing": 0, "attention": 1, "fixed": 2, "stopped": 3, "blocked": 4, "no action": 5}
STALE = 14 * 86400


def _ts(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")[:19] + "+00:00").timestamp()
    except (AttributeError, ValueError):
        return 0


def _org(domain):
    parts = (domain or "").lower().split(".")
    return ".".join(parts[-2:])


def diagnosis_context():
    host = {}
    for m, _ in prom_vector("last_over_time(mailcow_hostname_spf[15m])"):
        host = {"host": m.get("host", ""), "status": m.get("status"), "detail": known(m.get("detail", ""))}
    spf_ok = {(m.get("domain"), m.get("ip")): v for m, v in prom_vector("last_over_time(mailcow_spf_ip_authorized[15m])")}
    dkim = {m.get("domain"): m.get("status") for m, _ in prom_vector('last_over_time(mailcow_dns_check{check="DKIM"}[15m])')}
    return {"host": host, "spf_ok": spf_ok, "server_ips": {ip for _, ip in spf_ok}, "dkim": dkim, "domains": set(all_domains())}


def classify(r, ctx, admin):
    """Returns (group key, status, cause, fix) for a DMARC report row that is not a clean pass."""
    hf, ip = (r.get("header_from") or "").lower(), r.get("source_ip", "")
    net = (r.get("as_name") or "").split(" - ")[-1].rsplit(",", 1)[0].strip() or tr("an unknown network")
    spf, dkim, result = r.get("spf"), r.get("dkim"), r.get("result")
    spf_dom, dkim_dom = (r.get("spf_domain") or "").lower(), (r.get("dkim_domain") or "").lower()
    stale = time.time() - _ts(r.get("last")) > STALE
    ask = "" if admin else tr(" This is a server setting: ask the mail server administrator.")

    if r.get("own_server") == "yes":
        host = ctx["host"].get("host", "")
        if hf and (hf == host or (hf not in ctx["domains"] and _org(hf) in {_org(d) for d in ctx["domains"]})):
            fixed = ctx["host"].get("status") == "ok"
            return (("host", hf), "fixed" if fixed else ("stopped" if stale else "needs fixing"),
                    tr("Bounce messages sent as MAILER-DAEMON@{hf}", hf=hf),
                    (tr("Fixed: {hf} now has an SPF record.", hf=hf) if fixed else
                     tr("Publish the DNS record {hf} TXT \"v=spf1 a -all\". Postfix sends bounces and delivery notices from "
                        "MAILER-DAEMON@{hf2} with an empty envelope sender, so receivers check SPF for {hf3} itself. Without "
                        "a record they fail DMARC under {org}'s policy and land in spam, so real senders never see the bounce.", hf=hf, hf2=hf, hf3=hf, org=_org(hf))) + ask)
        if spf != "pass":
            domain = spf_dom or hf
            ok = ctx["spf_ok"].get((domain, ip), ctx["spf_ok"].get((hf, ip)))
            kind = "ip6" if ":" in ip else "ip4"
            moved = ip not in ctx["server_ips"] and bool(ctx["server_ips"])
            status = "fixed" if ok == 1 or moved else ("stopped" if stale else "needs fixing")
            fix = (tr("Fixed: the SPF record for {domain} allows {ip} now.", domain=domain, ip=ip) if ok == 1 else
                   tr("Fixed: mail no longer leaves from {ip}. The server now sends only from addresses its SPF records allow "
                      "(SNAT_TO_SOURCE / SNAT6_TO_SOURCE in mailcow.conf).", ip=ip) if moved else
                   tr("This server sent mail from {ip}, which the SPF record for {domain} does not allow. Add \"{kind}:{ip2}\" "
                      "to that record, or remove the address from the server so mail always leaves from an allowed "
                      "one.{dmarc}{has}", ip=ip, domain=domain, kind=kind, ip2=ip, dmarc=tr(" DMARC still passed because the DKIM signature was valid, but anything that breaks the signature " "(forwarding, mailing lists) would then fail.") if result == "pass" else "", has=tr(" It has not happened since {last}, but the address is still on the server.", last=r.get('last', '')[:10]) if stale and ok == 0 else ""))
            return (("spf-own", hf, ip), status, tr("Server address {ip} is not in SPF", ip=ip), fix + ask)
        if dkim != "pass":
            published = ctx["dkim"].get(hf) == "ok"
            return (("dkim-own", hf), "stopped" if stale else ("needs fixing" if not published else "attention"),
                    tr("Mail from this server for {hf} was not signed", hf=hf),
                    (tr("The DKIM key for {hf} is not published correctly; see Domains.", hf=hf) if not published else
                     tr("The key for {hf} is fine, so some messages simply went out without a signature. Typical sources are "
                        "rspamd's own DMARC reports (rspamd does not sign them) and scripts or devices that hand mail "
                        "straight to port 25. Send such mail through a mailbox with a login instead.", hf=hf))
                    + (tr(" Not seen since {last}.", last=r.get('last', '')[:10]) if stale else "") + ask)
        return (("own-other", hf), "attention", tr("Mail from this server failed DMARC"), tr("Check the raw reports for details.{ask}", ask=ask))

    # Mail from other servers.
    host = ctx["host"].get("host", "")
    if hf and hf == host:
        return (("host-forward", hf), "no action", tr("Your bounce messages, forwarded by {net}", net=net),
                tr("A bounce from MAILER-DAEMON@{hf} was forwarded on by its recipient. It fails for the same reason as the "
                   "bounce messages themselves, and the same SPF record for {hf2} fixes it.", hf=hf, hf2=hf))
    if result == "pass" and dkim == "pass" and spf != "pass":
        return (("forward", hf), "no action", tr("Forwarded by recipients' mail providers"),
                tr("Someone who receives your mail forwards it to another provider. The forwarding server is not in your SPF, "
                   "but your DKIM signature survives, so DMARC passes. Nothing to fix."))
    if result == "pass" and spf == "pass" and dkim != "pass":
        return (("nodkim", hf, net), "no action", tr("{net} sends as {hf} without DKIM", net=net, hf=hf),
                tr("{net} is allowed by your SPF record, so DMARC passes. If it is a service you use, turn on DKIM signing "
                   "for {hf} there so the mail also survives forwarding.", net=net, hf=hf))
    if result != "pass" and (dkim_dom.endswith(_org(hf)) or "srs" in spf_dom or "forwarding" in spf_dom):
        return (("broken-forward", hf), "no action", tr("Forwarded and changed on the way"),
                tr("A forwarder or mailing list changed the message, which breaks your DKIM signature, and its server is not "
                   "in your SPF. This happens with some forwarding setups; there is nothing to fix on your side."))
    blocked = r.get("disposition") in ("quarantine", "reject")
    policy = r.get("policy") or "none"
    if blocked:
        handled = (tr("Receivers quarantined it as your DMARC policy asks. ") if r.get("disposition") == "quarantine" else
                   tr("Receivers rejected it as your DMARC policy asks. "))
    elif policy == "none":
        handled = tr("The DMARC policy for {org} is p=none, so receivers delivered it anyway. Consider p=quarantine. ", org=_org(hf))
    else:
        handled = (tr("Your policy asks receivers to {policy} such mail, but this one delivered it anyway, which receivers "
                      "may do for mail they recognise as forwarded. ", policy=policy))
    return (("spoof", hf, net), "blocked" if blocked else "attention", tr("Mail you did not send, from {net}", net=net),
            tr("{handled}If {net} is a service you actually use (newsletters, CRM, website forms), add it to the SPF record "
               "of {hf} or set up DKIM signing there. Otherwise no action is needed.", handled=handled, net=net, hf=hf))


def dmarc_diagnosis(s, w):
    now = time.time()
    span = Span(min(w.start, now - 90 * 86400), w.end)
    base = L("service:dmarc", s.domain_field("domain"))
    rows = logs_rows(span, f"{base} -(spf:pass dkim:pass) | stats by (header_from, source_ip, as_name, country, own_server, spf, "
                           f"spf_domain, dkim, dkim_domain, result, disposition, policy) sum(n) n, max(_time) last | limit 5000")
    ctx = diagnosis_context()
    groups = {}
    for r in rows:
        key, status, cause, fix = classify(r, ctx, s.everything)
        g = groups.setdefault(key, {"status": status, "cause": cause, "fix": fix, "domain": (r.get("header_from") or "").lower(),
                                    "from": set(), "n": 0, "last": ""})
        g["n"] += num(r.get("n"))
        if (r.get("last") or "") > g["last"]:
            g["last"] = r.get("last") or ""
        owner = (r.get("as_name") or "").split(" - ")[-1].rsplit(",", 1)[0].strip()
        g["from"].add(f"{r.get('source_ip', '')} ({owner})" if owner else r.get("source_ip", ""))
    out = []
    for g in groups.values():
        src = sorted(g["from"])
        g["from"] = ", ".join(src[:2]) + (tr(" and {src} more", src=len(src) - 2) if len(src) > 2 else "")
        out.append(g)
    out.sort(key=lambda g: (DIAG_STATUS_ORDER.get(g["status"], 9), -g["n"]))
    return out


def tab_why(s, w, b):
    """Why mail in the domains' names fails, and what to do about it."""
    if no_reports(s, b):
        return
    b.section(None,
              tr("Every SPF, DKIM or DMARC failure in the reports, sorted into causes, with what to do about it. Covers the "
                 "last 90 days, or the selected range if longer. Failures marked “no action” are normal on the internet."))
    memo, lock = {}, threading.Lock()

    def data():
        with lock:
            if "v" not in memo:
                memo["v"] = dmarc_diagnosis(s, w)
            return memo["v"]

    def total(*statuses):
        return sum(g["n"] for g in data() if g["status"] in statuses)
    b.add("full", stats_panel(
        (tr("Needs fixing"), lambda: total("needs fixing"),
         {"status_fn": lambda v: "critical" if v else "good", "hint": tr("Failures caused by your own setup that are still happening.")}),
        (tr("Already fixed or stopped"), lambda: total("fixed", "stopped"),
         {"hint": tr("Problems that caused failures earlier but are fixed in DNS now or have not happened for two weeks.")}),
        (tr("Forwarding, harmless"), lambda: total("no action"),
         {"hint": tr("Failures caused by forwarding and services that pass anyway. Expected; nothing to fix.")}),
        (tr("Spoofing blocked"), lambda: total("blocked", "attention"),
         {"hint": tr("Mail other people sent using your domains.")}),
    ))
    b.add("full", lambda: {"type": "table", "rows": data(), "empty": tr("No failures in the reports for this period."), "columns": [
        {"key": "status", "label": tr("Status"), "pills": {"needs fixing": "fail", "attention": "yes", "fixed": "pass", "stopped": "pass",
                                                      "blocked": "pass", "no action": ""}},
        {"key": "cause", "label": tr("Cause")}, {"key": "domain", "label": tr("From domain")},
        {"key": "n", "label": tr("Messages"), "numeric": True}, {"key": "last", "label": tr("Last seen")},
        {"key": "fix", "label": tr("What to do")}, {"key": "from", "label": tr("Sent from")}]}, title=tr("Causes"))


def no_reports(s, b):
    """Says how to get DMARC reports when none ever came; True if so."""
    base = L("service:dmarc", s.domain_field("domain"))
    now = time.time()
    if not logs_value(Span(now - KEEP_DAYS * 86400, now), base + " | stats sum(n) v"):
        b.section(tr("Mail sent in your name (DMARC reports)"),
                  tr("No DMARC reports have arrived yet. Large providers send a daily report about all mail using your "
                     "domains to the address in each domain's DMARC record (rua=). {point}", point=tr("Point rua= at a mailbox on this server and set DMARC_MAILBOX in mailcow-insights' .env to that " "mailbox; reports then appear here within a day.") if s.everything else tr("Ask your administrator to set this up; reports then appear here within a day.")))
        b.add("full", lambda: {"type": "stats", "items": [stat(tr("Reports received"), 0, None, tr("In the last {n} days.", n=KEEP_DAYS))]})
        return True
    return False


def tab_who(s, w, b):
    """Mail sent in the name of the domains in scope, from DMARC aggregate reports."""
    if no_reports(s, b):
        return
    base = L("service:dmarc", s.domain_field("domain"))
    failed = base + " result:fail"
    b.section(None, note=
              tr("Built from the DMARC reports that large providers such as Google, Microsoft and Yahoo send every day about "
                 "mail using your domains. Each report covers about a day and arrives a day or two later, so the last two "
                 "days are always incomplete."))
    b.add("full", stats_panel(
        (tr("Messages reported"), lambda: logs_value(w, base + " | stats sum(n) v"), {}),
        (tr("Passed DMARC"), lambda: logs_value(w, base + " result:pass | stats sum(n) v"), {}),
        (tr("Failed, sent from elsewhere"), lambda: logs_value(w, failed + " own_server:no | stats sum(n) v"),
         {"hint": tr("Mail using your domain that did not come from this server. Usually spoofing; forwarding and mailing "
                     "lists also land here."),
          "status_fn": lambda v: warn_if(v)}),
        (tr("Failed, sent from this server"), lambda: logs_value(w, failed + " own_server:yes | stats sum(n) v"),
         {"hint": tr("Should be zero. Anything else points to a DKIM or SPF problem with your own mail."),
          "status_fn": lambda v: warn_if(v, "critical")}),
        (tr("Reporting organisations"), lambda: logs_value(w, base + " | stats count_uniq(reporter) v"), {}),
    ))
    b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series":
                           said(logs_series(w, base + " | stats by (result) sum(n) v", "result"))},
          title=tr("Reported messages by DMARC result"))
    b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series":
                           logs_series(w, base + " | stats by (domain) sum(n) v", "domain")},
          title=tr("Reported messages by domain"))
    b.add("full", lambda: {"type": "table", **table_from(
        logs_rows(w, f"{base} | stats by (header_from, as_name, country, own_server, result) sum(n) n | sort by (n desc) | limit 30"),
        [("header_from", tr("From domain")), ("as_name", tr("Sending network")), ("country", tr("Country")),
         ("own_server", tr("This server")), ("result", "DMARC"), ("n", tr("Messages"))], numeric={"n"})},
          title=tr("Senders using your domains"))
    b.add("full", lambda: {"type": "table", **table_from(
        logs_rows(w, f"{failed} own_server:no | stats by (header_from, source_ip, as_name, country, spf, dkim, disposition) sum(n) n | sort by (n desc) | limit 30"),
        [("header_from", tr("From domain")), ("source_ip", "IP"), ("as_name", tr("Network")), ("country", tr("Country")),
         ("spf", "SPF"), ("dkim", "DKIM"), ("disposition", tr("Action taken")), ("n", tr("Messages"))], numeric={"n"})},
          title=tr("Failures from other senders"))


def tab_load(s, w, b):
    cpu = '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))'
    mem = "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)"
    disk = '100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})'
    b.section()
    b.add("full", stats_panel(
        ("CPU", lambda: prom_value(cpu), {"unit": "percent", "status_fn": lambda v: "critical" if v > 90 else "warning" if v > 70 else "good"}),
        (tr("Memory"), lambda: prom_value(mem), {"unit": "percent", "status_fn": lambda v: "critical" if v > 95 else "warning" if v > 85 else "good"}),
        (tr("Disk (/)"), lambda: prom_value(disk), {"unit": "percent", "status_fn": lambda v: "critical" if v > 90 else "warning" if v > 80 else "good"}),
        (tr("Load (1 min)"), lambda: prom_value("node_load1"), {}),
        (tr("Uptime"), lambda: prom_value("time() - node_boot_time_seconds"), {"unit": "duration"}),
        (tr("Messages scanned"), lambda: prom_value(f"increase(rspamd_scanned_total[{RANGES[w.name][0]}s])"), {"hint": tr("By rspamd in the selected range.")}),
    ))
    b.add("half", lambda: {"type": "timeseries", "kind": "lines", "unit": "percent", "series":
                           prom_series(w, f"avg_over_time(({cpu})[{w.step}s:{max(300, w.step // 168)}s])", names={"": "CPU"}) +
                           prom_series(w, f"avg_over_time(({mem})[{w.step}s:{max(300, w.step // 168)}s])", names={"": "memory"})},
          title=tr("CPU and memory"))
    b.add("half", lambda: {"type": "timeseries", "kind": "lines", "unit": "bytes", "series": prom_series(
        w, 'node_filesystem_size_bytes{fstype!~"tmpfs|overlay"} - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"}', "mountpoint")},
          title=tr("Disk used"))
    b.add("third", lambda: {"type": "timeseries", "kind": "lines", "unit": "Bps", "series":
                           prom_series(w, f'sum(rate(node_network_receive_bytes_total{{device!~"lo|veth.*|br-.*|docker.*|tailscale.*"}}[{max(w.step, 300)}s]))', names={"": "in"}) +
                           prom_series(w, f'sum(rate(node_network_transmit_bytes_total{{device!~"lo|veth.*|br-.*|docker.*|tailscale.*"}}[{max(w.step, 300)}s]))', names={"": "out"})},
          title=tr("Network traffic"))
    b.add("third", lambda: {"type": "timeseries", "kind": "lines", "unit": "s", "series":
                           prom_series(w, "rspamd_scan_time_average", names={"": "average scan time"})},
          title=tr("Spam filter scan time"))
    b.add("third", lambda: {"type": "timeseries", "kind": "lines", "series": said(prom_series(
        w, f"max by (queue) (max_over_time(mailcow_postfix_queue_messages[{w.step}s]))", "queue"))},
          title=tr("Mail queue over time"))


# ---------------------------------------------------------------- threats

THREATS = {
    "virus": '("CLAM_VIRUS" OR "VIRUS_FOUND")',  # mailcow's composite VIRUS_FOUND replaces CLAM_VIRUS
    "phishing": '("PHISHING" OR "PHISHED_OPENPHISH" OR "PHISHED_PHISHTANK")',
    "spoofing": '("DMARC_POLICY_REJECT" OR "DMARC_POLICY_QUARANTINE")',
    "bad attachment": '("BAD_FILE_EXT" OR "ARCHIVE_WITH_EXECUTABLE" OR "MIME_BAD_EXTENSION" OR "MIME_DOUBLE_BAD_EXTENSION" OR "OLETOOLS")',
}
THREAT_SYMBOL = re.compile(r"\b(VIRUS_FOUND|CLAM_VIRUS|PHISHING|PHISHED_OPENPHISH|PHISHED_PHISHTANK|DMARC_POLICY_REJECT|DMARC_POLICY_QUARANTINE|"
                           r"BAD_FILE_EXT|ARCHIVE_WITH_EXECUTABLE|MIME_BAD_EXTENSION|MIME_DOUBLE_BAD_EXTENSION|OLETOOLS)\([^)]*\)\{([^}]*)\}")
THREAT_NAMES = Words({"VIRUS_FOUND": "Virus or malicious link", "CLAM_VIRUS": "Virus or malicious link", "PHISHING": "Phishing link", "PHISHED_OPENPHISH": "Known phishing site",
                "PHISHED_PHISHTANK": "Known phishing site", "DMARC_POLICY_REJECT": "Spoofed sender (DMARC reject)",
                "DMARC_POLICY_QUARANTINE": "Spoofed sender (DMARC quarantine)", "BAD_FILE_EXT": "Dangerous attachment",
                "ARCHIVE_WITH_EXECUTABLE": "Archive containing a program", "MIME_BAD_EXTENSION": "Dangerous attachment",
                "MIME_DOUBLE_BAD_EXTENSION": "Disguised attachment", "OLETOOLS": "Office macro"})
SYMBOL_HELP = Words({
    "VIRUS_FOUND": "Virus scanner found malware",
    "BAYES_SPAM": "Looks like mail users marked as spam", "RBL_SPAMHAUS_CSS": "Sender on Spamhaus spam list",
    "RBL_SPAMHAUS_SBL": "Sender on Spamhaus spam list", "RBL_SPAMHAUS_XBL": "Sender is a hijacked machine",
    "RBL_SPAMHAUS_PBL": "Sender is a home connection", "RBL_MAILSPIKE_BAD": "Sender has a poor reputation",
    "RBL_SENDERSCORE_REPUT_0": "Sender has a poor reputation", "BAD_REP_POLICIES": "Passes checks but has bad reputation",
    "IP_REPUTATION_SPAM": "Sending network sent spam before", "FUZZY_DENIED": "Matches known spam",
    "FISHY_TLD": "Sender uses a domain ending often abused", "MISSING_DATE": "No date header",
    "HFILTER_HOSTNAME_UNKNOWN": "Sending server has no proper name", "RDNS_NONE": "Sending server has no reverse DNS",
    "MANY_INVISIBLE_PARTS": "Hidden text in the message", "R_SPF_FAIL": "Sender not allowed by SPF",
    "R_SPF_SOFTFAIL": "Sender not fully allowed by SPF", "R_DKIM_REJECT": "Broken DKIM signature",
    "DMARC_POLICY_REJECT": "Fails the sender's DMARC policy", "DMARC_POLICY_QUARANTINE": "Fails the sender's DMARC policy",
    "SUBJ_ALL_CAPS": "Subject in capitals", "URIBL_BLACK": "Contains a blocklisted link", "DBL_SPAM": "Contains a blocklisted link",
    "SURBL_MULTI": "Contains a blocklisted link", "PHISHING": "Link pretends to go elsewhere", "CLAM_VIRUS": "Virus scanner hit",
    "FORGED_RECIPIENTS": "Recipients do not match the envelope", "ONCE_RECEIVED": "Sent directly from the source",
    "SPAM_FLAG": "Already marked as spam", "ABUSE_SURBL": "Contains a blocklisted link", "MV_CASE": "Unusual header casing",
    "FROM_NEQ_ENVFROM": "Visible sender differs from envelope sender", "TO_DN_NONE": "Recipient without a name",
    "URIBL_GREY": "Contains a link on a grey list", "SUSPICIOUS_URL_IN_SUSPICIOUS_MESSAGE": "Suspicious link in a suspicious message",
    "RBL_VIRUSFREE_BOTNET": "Sender is part of a botnet", "RCVD_IN_DNSWL_NONE": "Sender not on any allow list",
    "HAS_X_PRIO_ONE": "Marked as urgent", "MIME_HTML_ONLY": "HTML without a text version", "R_PARTS_DIFFER": "Text and HTML versions differ",
    "FREEMAIL_FROM": "Sent from a free mail account", "FREEMAIL_REPLYTO": "Replies go to a free mail account",
    "REPLYTO_DOM_NEQ_FROM_DOM": "Replies go to a different domain", "HTML_SHORT_LINK_IMG_1": "Mostly an image with a link",
    "ZERO_FONT": "Hidden zero-size text", "NEURAL_SPAM": "Neural network rated it spam", "GREYLIST": "Greylisted first",
    "RSPAMD_URIBL": "Contains a blocklisted link", "SEM_URIBL": "Contains a blocklisted link", "MAILCOW_BLACK": "On {site}'s block list",
    "SPAMHAUS_ZEN": "Sender on Spamhaus list", "RECEIVED_SPAMHAUS_XBL": "Relayed via a hijacked machine",
    "DATE_IN_PAST": "Dated in the past", "DATE_IN_FUTURE": "Dated in the future", "MSBL_EBL": "Contains a blocklisted email address",
})


def symbol_text(sym, other=None):
    return SYMBOL_HELP[sym].replace("{site}", site()) if sym in SYMBOL_HELP else sym.replace("_", " ").lower().capitalize() if other is None else other


SYMBOL_RE = re.compile(r"[\[,]([A-Z][A-Z0-9_]+)\((-?[\d.]+)\)")
COUNTRY = q(r"ASN\(0\.00\)\{asn:\d+, ipnet:[^,]+, country:(?P<cc>[A-Z]{2})")


def inbound_spam(s):
    return L(SPAM, '-"RCVD_VIA_SMTP_AUTH"', s.rcpt())


SPAM_ACTIONS = 'action:in("add header", "rewrite subject", "reject")'


def tab_threats(s, w, b):
    """Dangerous mail the server stopped."""
    scanned = inbound_spam(s)
    b.section()
    tiles = [({"bad attachment": tr("Dangerous attachments"), "spoofing": tr("Spoofed senders"), "virus": tr("Virus"), "phishing": tr("Phishing")}[name],
              (lambda f=f: logs_value(w, f"{scanned} {f} | stats count() v")),
              {"status_fn": (lambda v: "critical" if v else "good") if name in ("virus", "phishing") else (lambda v: "warning" if v else "good"),
               "hint": {"virus": tr("Messages the virus scanner flagged, including links to known malware."),
                        "phishing": tr("Links that pretend to lead somewhere else, or to known phishing sites. Some "
                                       "newsletters trip this check because their links pass through tracking domains."),
                        "spoofing": tr("Senders pretending to be a domain whose DMARC policy says they are not allowed to."),
                        "bad attachment": tr("Programs, scripts or macro documents attached to mail.")}[name]})
             for name, f in THREATS.items()]
    if not s.personal:
        dmarc_failed = L("service:dmarc", s.domain_field("domain")) + " result:fail own_server:no"
        tiles.append((tr("Spoofing your domains"), lambda: logs_value(w, dmarc_failed + " | stats sum(n) v"),
                      {"hint": tr("Mail other servers sent using your domains that failed DMARC. See Domains for who they are."),
                       "status_fn": lambda v: warn_if(v)}))
    b.add("full", stats_panel(*tiles))
    b.add("full", lambda: {"type": "timeseries", "kind": "bars", "series": [
        x for name, f in THREATS.items() for x in logs_series(w, f"{scanned} {f} | stats count() v", names={"": name})]},
          title=tr("Threats over time"))
    b.add("full", lambda: recent_threats(s, w), title=tr("Latest threats"),
          note=tr("What was held can be previewed, released or deleted under Held."))


def tab_filter(s, w, b):
    """What the spam filter did, and why. Mailbox users also see here why mail was refused and how senders were checked."""
    scanned = inbound_spam(s)
    bad = L(scanned, SPAM_ACTIONS)
    rejected = L(REJECTED, s.addr("to"))
    who = tr("you" if s.personal else "your mailboxes" if not s.everything else "this server")

    b.section(None, tr("What the spam filter did with mail sent to {who}. Mail that is turned away is mostly greylisted: "
                         "legitimate senders get past that by retrying a few minutes later.", who=who))
    b.add("full", stats_panel(
        (tr("Spam caught"), lambda: logs_value(w, bad + " | stats count() v"), {"hint": tr("Moved to junk or refused.")}),
        (tr("Moved to junk"), lambda: logs_value(w, L(scanned, 'action:in("add header", "rewrite subject")') + " | stats count() v"),
         {"hint": tr("Accepted, but marked as spam so it lands in the junk folder.")}),
        (tr("Refused as spam"), lambda: logs_value(w, L(scanned, 'action:="reject"') + " | stats count() v"),
         {"hint": tr("Scored so high that the server refused it.")}),
        (tr("Turned away before checks"), lambda: logs_value(w, rejected + " | stats count() v"),
         {"hint": tr("Refused or greylisted before the content was looked at. Mostly greylisting (legitimate senders retry) "
                     "and blocklisted senders.")}),
    ))
    b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series":
                           logs_series(w, L(SPAM, s.rcpt()) + " | stats by (action) count() v", "action", names=
                                       {"no action": "clean", "greylist": "greylisted", "add header": "junk",
                                        "rewrite subject": "junk (subject)", "soft reject": "delayed", "reject": "refused"})},
          title=tr("Spam filter verdicts"), note=tr("Every message checked by the spam filter, by what happened to it."))
    b.add("half", lambda: {"type": "bars", "items": [
        {"label": r.get("cc"), "cc": r.get("cc"), "value": num(r.get("v"))} for r in
        logs_rows(w, f"{bad} | extract_regexp {COUNTRY} | stats by (cc) count() v | sort by (v desc) | limit 12") if r.get("cc")]},
          title=tr("Where spam comes from"), unit="messages", note=tr("Country of the sending network."))
    b.add("half", lambda: top_symbols(w, bad), title=tr("Why it was marked as spam"),
          note=tr("The spam filter's rules that fired most often on spam."))
    if s.personal:
        refusals(s, w, b)
        tab_checks(s, w, b)


def refusals(s, w, b, size="half"):
    rejected = L(REJECTED, s.addr("to"))
    b.add(size, lambda: {"type": "table", **table_from(
        logs_rows(w, f"{rejected} | {REASON} | stats by (reason) count() v | sort by (v desc) | limit 12"),
        [("reason", tr("Reason")), ("v", tr("Messages"))], numeric={"v"})},
          title=tr("Why mail was refused"), note=tr("Turned away before delivery."))


def tab_refused(s, w, b):
    """Mail the server did not take."""
    rejected = L(REJECTED, s.addr("to"))
    b.section(None, tr("Mail that is turned away is mostly greylisted: legitimate senders get past that by retrying a few minutes later."))
    b.add("full", stats_panel(
        (tr("Turned away before checks"), lambda: logs_value(w, rejected + " | stats count() v"),
         {"hint": tr("Refused or greylisted before the content was looked at. Mostly greylisting (legitimate senders retry) "
                     "and blocklisted senders.")}),
        (tr("Refused as spam"), lambda: logs_value(w, L(inbound_spam(s), 'action:="reject"') + " | stats count() v"),
         {"hint": tr("Scored so high that the server refused it.")}),
    ))
    b.add("full", lambda: {"type": "timeseries", "kind": "bars", "series": one_series(w, rejected + " | stats count() v", "refused")},
          title=tr("Refused over time"))
    refusals(s, w, b, "full")


def tab_teach(s, w, b):
    b.section()
    b.add("full", lambda: {"type": "guide", "items": training_tips(s)}, type="guide", title=tr("Train the spam filter"))


def tab_checks(s, w, b):
    """Whether incoming mail could prove who sent it."""
    scanned = inbound_spam(s)
    b.section(tr("Sender checks") if s.personal else None,
              tr("Share of incoming mail whose sender proved who they are, like Google Postmaster Tools reports. Low numbers "
                 "are normal for small senders; spoofed mail fails here."))

    def auth():
        total = logs_value(w, f"{scanned} | stats count() v") or 0
        def pct(sym):
            return round(100 * logs_value(w, f'{scanned} "{sym}" | stats count() v') / total, 1) if total else None
        return {"type": "stats", "items": [
            stat(tr("SPF passed"), pct("R_SPF_ALLOW"), "percent", tr("The sending server is listed in the sender domain's SPF "
                                                               "record.")),
            stat(tr("DKIM passed"), pct("R_DKIM_ALLOW"), "percent", tr("The message carries a valid signature from the sender's "
                                                               "domain.")),
            stat(tr("DMARC passed"), pct("DMARC_POLICY_ALLOW"), "percent", tr("SPF or DKIM passed for the domain shown in From.")),
            stat(tr("Messages checked"), total)]}
    b.add("full", auth)
    b.add("full", lambda: {"type": "timeseries", "kind": "lines", "unit": "percent", "series": auth_series(w, scanned)},
          title=tr("Authentication pass rate over time"))


def bold(text):
    """"Move it to **Junk**." as a list of [text, bold] parts."""
    return [[part, i % 2] for i, part in enumerate(text.split("**")) if part]


def training_tips(s):
    """How to teach the filter, as lists of [text, bold] parts; names the mailbox's own extra junk folders."""
    other = (storage_state(s)["summary"] or {}).get("otherJunk") or []
    tips = [tr("**Spam in your inbox:** move it to the **Junk** folder in your mail app. The server learns from that, so "
               "similar mail is caught next time."),
            tr("**Genuine mail in Junk:** move it back to the inbox. That teaches the filter it was not spam."),
            tr("Only the folder named exactly **Junk** trains the filter. Deleting spam teaches it nothing.")]
    if other:
        tips.append(tr("**Note:** you also have **{other}** (made by Outlook or another app). Moving mail there does not "
                       "train the filter; use **Junk** instead, or set your app to use it as its junk folder.", other=', '.join(other)))
    tips += [tr("Messages held back before they reached you are under **Held**, where **Learn as spam** does the same."),
             tr("To always block one sender, sign in to {site}, open **Spam filter** and add the address to your blacklist.", site=site())]
    return [bold(t) for t in tips]


def country_name(cc):
    return cc or tr("unknown")


def auth_series(w, scanned):
    total = logs_series(w, f"{scanned} | stats count() v", names={"": "t"})
    if not total:
        return []
    t = total[0]["values"]
    out = []
    for sym, name in (("R_SPF_ALLOW", "SPF"), ("R_DKIM_ALLOW", "DKIM"), ("DMARC_POLICY_ALLOW", "DMARC")):
        found = logs_series(w, f'{scanned} "{sym}" | stats count() v', names={"": name})
        vals = found[0]["values"] if found else [0] * len(t)
        out.append({"name": name, "values": [round(100 * v / tv, 1) if tv else None for v, tv in zip(vals, t)]})
    return out


def top_symbols(w, bad):
    counts = {}
    for r in logs_rows(w, f"{bad} | sort by (_time desc) | limit 5000 | fields _msg"):
        for sym, score in SYMBOL_RE.findall(r.get("_msg", "")):
            if float(score) > 0.5:
                counts[sym] = counts.get(sym, 0) + 1
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:12]
    return {"type": "bars", "unit": "messages", "items": [
        {"label": symbol_text(sym), "hint": sym, "value": n} for sym, n in top]}


def quarantine_in_scope(s):
    doms = s.domains
    out = []
    for it in notify.quarantine():
        rcpt = (it.get("rcpt") or "").lower()
        if s.personal and rcpt != s.user:
            continue
        if doms is not None and rcpt.rsplit("@", 1)[-1] not in doms:
            continue
        out.append(it)
    return out


QUARANTINE_DAYS = 30


def tab_held(s, w, b):
    """Trends below the held messages, from the once-a-minute export of what is in quarantine now.
    The range picker does not apply: mailcow keeps quarantined mail for about 30 days."""
    end = int(math.ceil(time.time() / 86400) * 86400)
    f = Fixed(end - QUARANTINE_DAYS * 86400, end, 86400)
    d = notify.directory()
    items = [it for it in quarantine_in_scope(s) if f.start <= it["created"] < f.end]
    for it in items:
        it["_danger"] = notify.danger(it, notify.spam_levels(it["rcpt"], d))[0]
    now = time.time()
    b.section(tr("The last 30 days"),
              tr("From what is in quarantine now: messages that were released or deleted no longer count. {site} removes "
                 "quarantined mail after about 30 days.", site=site()))

    # The list above already shows what is in quarantine now; these tiles show the pace.
    def since(sec):
        return sum(1 for it in items if it["created"] >= now - sec)
    days = {}
    for it in items:
        day = datetime.fromtimestamp(it["created"], timezone.utc).strftime("%Y-%m-%d")
        days[day] = days.get(day, 0) + 1
    busiest = max(days.items(), key=lambda kv: kv[1]) if days else None
    b.add("full", stats_panel(
        (tr("Last 24 hours"), lambda: since(86400), {}),
        (tr("Last 7 days"), lambda: since(7 * 86400), {}),
        (tr("Per day, on average"), lambda: round(len(items) / QUARANTINE_DAYS, 1), {"hint": tr("Over the last 30 days.")}),
        (tr("Busiest day"), lambda: busiest[1] if busiest else 0,
         {"hint": f"{busiest[0]} (UTC)." if busiest else tr("Nothing quarantined in the last 30 days.")}),
    ))

    def per_day():
        n = f.points
        held_v, junk_v = [0] * n, [0] * n
        for it in items:
            i = int((it["created"] - f.start) // f.step)
            if 0 <= i < n:
                (held_v if it["action"] == "reject" else junk_v)[i] += 1
        return with_window(f, {"type": "timeseries", "kind": "bars",
                               "series": [{"name": tr("held"), "values": held_v}, {"name": tr("junk copy"), "values": junk_v}]})
    b.add("full" if s.personal else "half", per_day, title=tr("Quarantined per day"))

    def reasons():
        counts = {}
        for it in items:
            for sym, score in it.get("symbols") or []:
                if float(score) > 0.5:
                    counts[sym] = counts.get(sym, 0) + 1
        top = sorted(counts.items(), key=lambda kv: -kv[1])[:10]
        return {"type": "bars", "unit": "messages", "items": [
            {"label": symbol_text(sym),
             "hint": sym, "value": n} for sym, n in top]}
    b.add("half", reasons, title=tr("Why they were quarantined"), note=tr("The spam filter's rules that fired most often on these "
                                                               "messages."))

    def senders():
        counts = {}
        for it in items:
            dom = (it.get("sender") or "").rsplit("@", 1)[-1].lower() or tr("(no sender)")
            counts[dom] = counts.get(dom, 0) + 1
        top = sorted(counts.items(), key=lambda kv: -kv[1])[:10]
        return {"type": "bars", "unit": "messages", "items": [{"label": k, "value": v} for k, v in top]}
    b.add("half", senders, title=tr("Top sending domains"), note=tr("Domain of the envelope sender, which spam often fakes."))

    if not s.personal:
        def per_mailbox():
            per = {}
            for it in items:
                r = per.setdefault(it["rcpt"].lower(), {"mailbox": it["rcpt"].lower(), "held": 0, "junk": 0, "high": 0})
                r["held" if it["action"] == "reject" else "junk"] += 1
                r["high"] += it["_danger"] == "High"
            rows = sorted(per.values(), key=lambda r: (-r["held"], -r["junk"]))[:25]
            return {"type": "table", "rows": rows, "empty": tr("Nothing quarantined in the last 30 days."),
                    "columns": [{"key": "mailbox", "label": tr("Mailbox")}, {"key": "held", "label": tr("Held"), "numeric": True},
                                {"key": "junk", "label": tr("Junk copies"), "numeric": True},
                                {"key": "high", "label": tr("High danger"), "numeric": True}]}
        b.add("half", per_mailbox, title=tr("Mailboxes with the most quarantined mail"))


def recent_threats(s, w):
    rows = logs_rows(w, f"{inbound_spam(s)} ({' OR '.join(THREATS.values())}) | sort by (_time desc) | limit 30 | fields _time, from, action, _msg")
    out = []
    rcpt_re = re.compile(r"\brcpts: ([^ ]+),? ")
    scope_re = s._addr_regex()
    for r in rows:
        msg = r.get("_msg", "")
        m = THREAT_SYMBOL.search(msg)
        sym, detail = (m.group(1), m.group(2)) if m else ("", "")
        rc = rcpt_re.search(msg)
        rcpts = re.findall(r"<([^>]+)>", rc.group(1)) if rc else []
        if scope_re:
            rcpts = [x for x in rcpts if re.search(scope_re, x)]
        out.append({"last": r.get("_time"), "what": THREAT_NAMES.get(sym, sym), "detail": detail[:80],
                    "from": r.get("from", ""), "to": ", ".join(rcpts[:3]), "action": ACTIONS.get(r.get("action", ""), r.get("action", ""))})
    cols = [("last", tr("When")), ("what", tr("Threat")), ("detail", tr("Detail")), ("from", tr("From"))] + \
           ([] if s.personal else [("to", tr("To"))]) + [("action", tr("What happened"))]
    return {"type": "table", "rows": out, "empty": tr("No threats in this period."),
            "columns": [{"key": k, "label": l} for k, l in cols]}


# ---------------------------------------------------------------- mail additions

class Fixed:
    """A window with explicit bounds and step, for widgets that ignore the range picker."""

    def __init__(self, start, end, step):
        self.start, self.end, self.step = int(start), int(end), int(step)
        self.points = (self.end - self.start) // self.step
        self.filter = f"_time:[{fmt(self.start)}, {fmt(self.end)})"


def with_window(win, panel):
    """Tells the browser the panel's own time axis when it differs from the page's range."""
    return {**panel, "start": win.start, "step": win.step}


def heatmap_panel(query):
    end = int(math.ceil(time.time() / 3600) * 3600)
    f = Fixed(end - 28 * 86400, end, 3600)
    series = logs_series(f, query)
    values = series[0]["values"] if series else [0] * f.points
    return {"type": "heatmap", "start": f.start, "step": 3600, "values": values}


def tab_delivery(s, w, b):
    b.section(None, tr("How reliably and securely this server delivers mail to other servers and accepts it "
                                      "from them, the measures delivery services such as SendGrid and Postmark report."))
    smtp_out = 'service:postfix program:"postfix/smtp"'

    def tiles():
        r = logs_rows(w, f'{smtp_out} status:* | stats count() if (status:sent) sent, count() if (status:bounced) bounced, '
                         f'count_uniq(queue_id) if (status:deferred) deferred')
        r = r[0] if r else {}
        sent, bounced, deferred = num(r.get("sent")), num(r.get("bounced")), num(r.get("deferred"))
        rate = round(100 * sent / (sent + bounced), 1) if sent + bounced else None
        tls = logs_rows(w, 'service:postfix program:"postfix/smtpd" ("TLS connection established from" OR "connect from") -disconnect '
                           '| stats count() if ("TLS connection established from") tls, count() if ("connect from") conn')
        tls = tls[0] if tls else {}
        tin = round(100 * num(tls.get("tls")) / num(tls.get("conn")), 1) if num(tls.get("conn")) else None
        trust = {x.get("trust"): num(x.get("n")) for x in logs_rows(
            w, f'{smtp_out} "TLS connection established to" | extract "]: <trust> TLS connection established to" | stats by (trust) count() n')}
        alltls = sum(trust.values())
        verified = round(100 * (trust.get("Verified", 0) + trust.get("Trusted", 0)) / alltls, 1) if alltls else None
        return {"type": "stats", "items": [
            stat(tr("Delivery rate"), rate, "percent", tr("Outgoing messages accepted by the receiving server, out of those "
                                                      "accepted or bounced."),
                 None if rate is None else "good" if rate >= 98 else "warning" if rate >= 90 else "critical"),
            stat(tr("Bounced"), bounced, None, tr("Permanently refused by the receiving server.")),
            stat(tr("Messages delayed"), deferred, None, tr("Temporarily refused and retried later. They count once each.")),
            stat(tr("Incoming connections encrypted"), tin, "percent", tr("Connections to port 25 that switched on TLS.")),
            stat(tr("Outgoing with verified certificate"), verified, "percent",
                 tr("Encrypted deliveries where the other server's certificate was checked. The rest were encrypted without "
                    "verification.")),
        ]}
    b.add("full", tiles)
    b.add("half", lambda: {"type": "timeseries", "kind": "bars", "series":
                           said(logs_series(w, "service:postfix status:* | stats by (status) count() v", "status"))},
          title=tr("Delivery status"))
    b.add("half", lambda: {"type": "timeseries", "kind": "lines", "unit": "s", "series":
                           logs_series(w, 'service:postfix status:sent | extract "delay=<delay>," | stats quantile(0.5, delay) v', names={"": "median"}) +
                           logs_series(w, 'service:postfix status:sent | extract "delay=<delay>," | stats quantile(0.95, delay) v', names={"": "95th percentile"})},
          title=tr("Delivery time"))
    b.add("half", lambda: {"type": "bars", "items": [
        {"label": r.get("domain"), "value": num(r.get("v"))} for r in
        logs_rows(w, OUTBOUND + ' | extract_regexp "@(?P<domain>[^@]+)$" from to | stats by (domain) count() v | sort by (v desc) | limit 12')]},
          title=tr("Where outgoing mail goes"), unit="messages")
    b.add("half", lambda: {"type": "bars", "unit": "connections", "items": [
        {"label": {"Verified": tr("Verified (DANE or policy)"), "Trusted": tr("Trusted certificate"), "Untrusted": tr("Encrypted, certificate not checked"),
                   "Anonymous": tr("Encrypted, no certificate")}.get(r.get("trust"), r.get("trust")), "value": num(r.get("n"))}
        for r in logs_rows(w, f'{smtp_out} "TLS connection established to" | extract "]: <trust> TLS connection established to" '
                              f'| stats by (trust) count() n | sort by (n desc)')]},
          title=tr("Encryption of outgoing connections"))
    b.add("full", lambda: {"type": "table", **table_from(
        logs_rows(w, f'{smtp_out} status:* to:* | extract_regexp "@(?P<domain>[^@]+)$" from to | stats by (domain) '
                     f'count() if (status:sent) sent, count() if (status:bounced) bounced, count_uniq(queue_id) if (status:deferred) deferred '
                     f'| sort by (sent desc) | limit 25'),
        [("domain", tr("Destination")), ("sent", tr("Delivered")), ("deferred", tr("Delayed")), ("bounced", tr("Bounced"))],
        numeric={"sent", "deferred", "bounced"})}, title=tr("Delivery by destination"))
    b.add("full", lambda: {"type": "table", **table_from(
        logs_rows(w, 'service:postfix status:in(deferred, bounced) | extract_regexp "status=\\\\w+ \\\\((?P<why>[^)]{0,90})" | stats by (status, to, why) count() v | sort by (v desc) | limit 15'),
        [("status", tr("Status")), ("to", tr("Recipient")), ("why", tr("Reason")), ("v", tr("Times"))], numeric={"v"})},
          title=tr("Deferred and bounced"))


# ---------------------------------------------------------------- account security

def hygiene_rows(s):
    sel = s.prom()
    rows = {}
    for metric, key in (("mailcow_mailbox_tfa", "tfa"), ("mailcow_mailbox_app_passwords", "apps"),
                        ("mailcow_mailbox_last_login_timestamp_seconds", "last")):
        for m, v in prom_vector(f"last_over_time({metric}{{{sel}}}[1h])"):
            r = rows.setdefault(m.get("mailbox", ""), {"mailbox": m.get("mailbox", ""), "domain": m.get("domain", ""),
                                                       "tfa": None, "apps": 0, "last": None})
            r[key] = v
    fsel = s.prom().replace("mailbox=~", "address=~")
    forwards = [{"address": m.get("address"), "target": m.get("target")}
                for m, _ in prom_vector(f"last_over_time(mailcow_alias_external_forward{{{fsel}}}[1h])")]
    return list(rows.values()), forwards


def own_account(s):
    """(the user's own protection row, addresses outside this server their mail is forwarded to)"""
    rows, forwards = hygiene_rows(s)
    return (rows[0] if rows else {}), [f["target"] for f in forwards if f["address"] == s.user]


def tab_safe(s, w, b):
    b.section()
    b.add("full", lambda: {"type": "steps", "items": safety_steps(s)}, type="steps", title=tr("Keeping your account safe"))

    def tiles():
        me, mine = own_account(s)
        a = (notify.mailbox(s.user) or {}).get("account") or {}
        age, exact = advice.password_age(a)
        return {"type": "stats", "items": [
            stat(tr("Two-factor login"), tr("On") if me.get("tfa") else tr("Off"),
                 hint=tr("Asks for a second step when you sign in to {site} or webmail. Turn it on in your account settings "
                         "on {site2}.", site=site(), site2=site()),
                 status="good" if me.get("tfa") else "warning")] + ([
            stat(tr("Passkey"), tr("Added") if a.get("passkey") else tr("None"), hint=tr("Signs you in with your fingerprint, face or a security key.")),
            stat(tr("Password changed"), tr("{span} ago", span=advice.span(age)) if exact else tr("Not on record"),
                 hint=tr("Use a long password that you use nowhere else."), status="warning" if advice.password_old(a) else "good"),
            stat(tr("Recovery address"), tr("Added") if a.get("recovery") else tr("None"), hint=tr("Lets you back in if you forget your password.")),
        ] if a.get("local") else []) + [
            stat(tr("App passwords"), me.get("apps", 0), hint=tr("Separate passwords for mail apps. Remove the ones you no longer "
                                                             "use.")),
            stat(tr("Forwarding outside"), len(mine), hint=(tr("Your mail is also sent to: {mine}", mine=", ".join(mine))) if mine else
                 tr("Your mail is not forwarded to other servers."), status="warning" if mine else None),
        ]}
    b.add("full", tiles)


# ---------------------------------------------------------------- health

DNS_CHECKS = ["MX", "SPF", "DKIM", "DMARC", "MTA-STS"]


def dns_rows(s):
    sel = s.prom()
    by = {}
    for m, _ in prom_vector(f"last_over_time(mailcow_dns_check{{{sel}}}[15m])"):
        d = by.setdefault(m.get("domain"), {"domain": m.get("domain")})
        d[m.get("check")] = {"status": m.get("status"), "detail": known(m.get("detail"))}
    order = {"problem": 0, "warning": 1, "info": 2, "ok": 3}
    rows = [r for d, r in by.items() if s.domains is None or d in s.domains]
    rows.sort(key=lambda r: (min(order.get((r.get(c) or {}).get("status"), 3) for c in DNS_CHECKS), r["domain"]))
    return rows


def blocklists(b, size="half"):
    b.add(size, lambda: {"type": "table", "rows": [
        {"ip": m.get("ip"), "list": m.get("list"), "state": {1: "listed", 0: "clean"}.get(v, "unknown")}
        for m, v in sorted(prom_vector("last_over_time(mailcow_dnsbl_listed[15m])"), key=lambda mv: (-mv[1], mv[0].get("list", "")))],
        "columns": [{"key": "ip", "label": tr("Address")}, {"key": "list", "label": tr("Blocklist")},
                    {"key": "state", "label": tr("Status"), "pills": {"listed": "fail", "clean": "pass"}}]}, title=tr("Blocklists"))


DNS_FILE = os.environ.get("INSIGHTS_DNS_FILE") or os.path.join(os.path.dirname(notify.DIRECTORY_FILE), "dns.json")


def domain_rows(s):
    """One row per domain: its DNS records, its mailboxes, and the mail other servers reported in its name in 7 days."""
    now = time.time()
    names = [d["domain"] for d in notify.directory()["domains"] if d["active"] and (s.domains is None or d["domain"] in s.domains)]
    v = in_parallel({
        "dns": lambda: {r["domain"]: r for r in dns_rows(s)},
        "sent": lambda: {(r.get("domain") or "").lower(): (num(r.get("n")), num(r.get("bad"))) for r in logs_rows(
            Span(now - 7 * 86400, now), L("service:dmarc", s.domain_field("domain")) + " | stats by (domain) sum(n) n, sum(n) if (result:fail) bad")}})
    dns, sent, boxes = v["dns"] or {}, v["sent"], {}
    for m in mailboxes_in_scope(s):
        boxes[m["domain"]] = boxes.get(m["domain"], 0) + 1
    return [{"domain": d, "checks": {c: dns.get(d, {}).get(c) for c in DNS_CHECKS}, "mailboxes": boxes.get(d, 0),
             "sent": None if sent is None else sent.get(d, (0, 0))[0], "failed": None if sent is None else sent.get(d, (0, 0))[1]}
            for d in sorted(set(names) | set(dns)) if s.domains is None or d in s.domains]


def tab_domains(s, w, b):
    b.section()
    b.add("full", lambda: {"type": "domains", "rows": domain_rows(s), "checks": DNS_CHECKS}, type="domains")
    if s.role != "admin":       # administrators have the blocklists on the Server page
        b.section(tr("Reputation of the server"), tr("The server's addresses on public spam blocklists, which makes other servers refuse its mail. Checked "
                                                     "hourly."))
        blocklists(b, "full")


def dns_fix(domain, check, status, facts, admin):
    """What to change in DNS for a record that is missing or wrong: {"text"} and, where it can be worked out, the
    record itself as {"type", "name", "value"}. `facts` is what the collector found, from dns.json."""
    d, host = (facts.get("domains") or {}).get(domain), facts.get("host", "")
    if status not in ("problem", "warning") or not d or not host:
        return None
    here = host in (d.get("mx") or [])

    def record(kind, name, value, text):
        return {"type": kind, "name": name, "value": value, "text": text}
    if check == "MX":
        if d.get("mx") is None:
            return {"text": tr("The lookup failed. It is tried again within the hour.")}
        return record("MX", domain, f"10 {host}.", (tr("Mail for this domain goes to {now} now. If it should arrive here, point the MX record at this server.", now=", ".join(d["mx"][:2]))
                                                   if d["mx"] else tr("Without an MX record other servers do not know where to deliver mail for this domain.")))
    if check == "SPF":
        if d.get("spf") is None:
            return {"text": tr("The lookup failed. It is tried again within the hour.")}
        if not d["spf"]:
            return record("TXT", domain, "v=spf1 mx -all" if here else f"v=spf1 a:{host} -all",
                          tr("Tells other servers which servers may send mail from this domain. If another service sends for you, add it before -all."))
        if len(d["spf"]) > 1:
            return {"text": tr("Merge the SPF records into one. With more than one, other servers ignore them all.")}
        now, last = d["spf"][0], re.compile(r"(^|\s)[+~?]?all\s*$", re.I)
        strict = last.sub(" -all", now) if last.search(now) else now if re.search(r"-all\s*$", now) else now + " -all"
        if status == "warning":
            return record("TXT", domain, strict, tr("The record leaves it to others what to do with mail from unknown servers. End it with -all once every service that sends for you is in it."))
        if last.search(now) and re.search(r"(^|\s)\+?all\s*$", now, re.I):
            return record("TXT", domain, strict, tr("The record allows every server in the world to send as you. End it with -all."))
        return record("TXT", domain, re.sub(r"(?i)^v=spf1", f"v=spf1 a:{host}", now), tr("The record does not list this server, so mail sent from here fails the check."))
    if check == "DKIM":
        key = d.get("dkim") or {}
        if not key.get("key"):
            return {"text": tr("This domain has no DKIM key yet. Create one in {site} under Configuration, ARC/DKIM keys, then publish it in DNS.", site=site()) if admin else
                    tr("This domain has no DKIM key yet. Ask the mail server administrator to create one.")}
        if key.get("found") is None:
            return {"text": tr("The lookup failed. It is tried again within the hour.")}
        return record("TXT", f"{key['selector']}._domainkey.{domain}", f"v=DKIM1;k=rsa;t=s;s=email;p={key['key']}",
                      tr("The key in DNS is not the one this server signs with. Replace it with this one.") if key["found"] else
                      tr("This server signs the domain's mail, but others cannot check it without the key in DNS."))
    if check == "DMARC":
        if d.get("dmarc") is None:
            return {"text": tr("The lookup failed. It is tried again within the hour.")}
        if d["dmarc"]:
            now = d["dmarc"][0]
            return record("TXT", f"_dmarc.{domain}", re.sub(r"(?i)\bp=\w+", "p=quarantine", now, count=1) if re.search(r"(?i)\bp=\w+", now) else now.rstrip("; ") + "; p=quarantine",
                          tr("The policy is p=none, so mail that fails the check is delivered anyway. With p=quarantine it goes to spam."))
        to = facts.get("reports", "")
        return record("TXT", f"_dmarc.{domain}", "v=DMARC1; p=quarantine" + (f"; rua=mailto:{to}" if to.endswith("@" + domain) else ""),
                      tr("Tells other servers what to do with mail that pretends to be from this domain."))
    return None


def domain_detail(s, domain):
    """Everything about one domain, for the panel that opens from a list. The caller has checked the scope."""
    row = next((r for r in domain_rows(s) if r["domain"] == domain), None)
    if not row:
        return None
    facts = read_json(DNS_FILE)
    row["fixes"] = [{"check": c, "status": x["status"], "detail": x["detail"], **fix} for c in DNS_CHECKS for x in [row["checks"].get(c)] if x
                    for fix in [dns_fix(domain, c, x["status"], facts, s.role == "admin")] if fix]
    row["names"] = DNS_CHECKS
    return row


def tab_status(s, w, b):
    """The server at a glance: one line per thing that must work."""
    b.section()

    def lines():
        v = in_parallel({
            "queue": lambda: prom_vector("sum(last_over_time(mailcow_postfix_queue_messages[15m]))"),
            "cert": lambda: prom_vector("min(last_over_time(mailcow_tls_cert_expiry_timestamp_seconds[1h])) - time()"),
            "lists": lambda: prom_vector("last_over_time(mailcow_dnsbl_listed[15m])"),
            "ptr": lambda: prom_vector("last_over_time(mailcow_ptr_ok[15m])"),
            "dns": lambda: dns_rows(s),
            "run": lambda: prom_vector('last_over_time(mailcow_container_running{stack!=""}[15m])'),
            "version": lambda: [notify.versions()]})

        def line(key, title, link, make):
            """make() gives (state, value, detail); without data the line says so."""
            state, value, detail = make(v[key]) if v[key] else ("unknown", tr("No data"), tr("Nothing was reported in the last 15 minutes."))
            return {"title": title, "state": state, "value": value, "detail": detail, "link": link}

        def queue(x):
            n = int(x[0][1])
            return ("critical" if n > 100 else "warning" if n > 20 else "good", tr("Normal") if n <= 20 else tr("Growing"),
                    tr("Nothing is waiting to be sent.") if not n else tr("{messages} waiting to be sent. A growing queue means outgoing mail is stuck.", messages=plural(n, "message")))

        def cert(x):
            days = int(x[0][1] // 86400)
            return ("critical" if days < 7 else "warning" if days < 21 else "good", tr("Valid") if days >= 21 else tr("Expires soon") if days >= 0 else tr("Expired"),
                    tr("{days} left. {site} renews it about 30 days before it expires.", days=plural(max(days, 0), "day"), site=site()))

        def lists(x):
            on = sorted({m.get("list", "") for m, n in x if n == 1})
            return ("critical" if on else "good", tr("Listed") if on else tr("On none"), tr("On {lists}. Other servers may refuse its mail.", lists=", ".join(on)) if on else
                    tr("Checked on {lists} every hour.", lists=plural(len({m.get("list") for m, _ in x}), "list")))

        def ptr(x):
            wrong = [m.get("ip", "") for m, n in x if n != 1]
            return ("critical" if wrong else "good", tr("Wrong") if wrong else tr("Matches"),
                    tr("{addresses} should point to {site}.", addresses=", ".join(wrong), site=site()) if wrong else tr("The server's addresses point to {site}, which many receivers require.", site=site()))

        def dns(x):
            bad = [r["domain"] for r in x if any((r.get(c) or {}).get("status") == "problem" for c in DNS_CHECKS)]
            return ("critical" if bad else "good", tr("{n} to fix", n=len(bad)) if bad else tr("In order"), ", ".join(bad[:3]) + (tr(" and {names} more", names=len(bad) - 3) if len(bad) > 3 else "") if bad else
                    tr("The records of {domains} are in place.", domains=plural(len(x), "domain")))

        def run(x):
            off = sorted(m.get("container", "") for m, n in x if not n)
            return ("critical" if off else "good", tr("{n} stopped", n=len(off)) if off else tr("All running"), ", ".join(off[:4]) if off else
                    tr("{n} services of the mail server and Insights.", n=len(x)))

        def version(x):
            m = x[0]
            if m.get("latest") and m["behind"]:
                return ("warning", tr("Security update") if m["security"] else tr("{latest} is out", latest=m["latest"]),
                        tr("{installed} is installed, {latest} is the newest.", installed=m["installed"], latest=m["latest"]))
            if not m.get("latest") or not m["fresh"]:
                return ("unknown", m["installed"] or tr("No data"), tr("Not compared with the newest version lately."))
            return ("good", tr("Up to date"), tr("{installed} is installed.", installed=m["installed"]) + " " + tr("Insights looks for a new version once a day."))

        def insights(x):
            m = x[0]
            if m["insights"]:
                return ("warning", tr("{latest} is out", latest=m["insights"]), tr("Run ./update.sh in /opt/mailcow-insights on the server."))
            return ("good", tr("Up to date"), tr("Insights looks for a new version once a day.")) if m["insights"] == "" else ("unknown", tr("No data"), tr("Not compared with the newest version lately."))
        return {"type": "lines", "items": [
            line("queue", tr("Mail queue"), "", queue), line("cert", tr("Certificate"), "", cert), line("lists", tr("Blocklists"), "", lists),
            line("ptr", tr("Reverse DNS"), "", ptr), line("dns", tr("Domain DNS"), "domains&tab=all", dns), line("run", tr("Services"), "server&tab=services", run),
            line("version", "mailcow", "", version), line("version", "Insights", "", insights)]}
    b.add("full", lines, type="lines")
    blocklists(b)
    b.add("half", lambda: {"type": "table", "rows": [
        {"ip": m.get("ip"), "ptr": m.get("ptr"), "state": "matches" if v == 1 else "does not match"}
        for m, v in prom_vector("last_over_time(mailcow_ptr_ok[15m])")],
        "columns": [{"key": "ip", "label": tr("Address")}, {"key": "ptr", "label": tr("Reverse DNS")},
                    {"key": "state", "label": tr("Hostname"), "pills": {"matches": "pass", "does not match": "fail"}}]},
          title=tr("Reverse DNS"))


def tab_services(s, w, b):
    b.section()

    def containers():
        rows = {}
        for m, v in prom_vector("last_over_time(mailcow_container_running[15m])"):
            if "stack" not in m:  # samples from before stacks were recorded
                continue
            rows[m["container"]] = {"container": m["container"], "stack": m["stack"], "state": "running" if v else "stopped",
                                    "health": "" if m.get("health") == "none" else m.get("health")}
        for metric, key in (("mailcow_container_restarts", "restarts"), ("mailcow_container_started_timestamp_seconds", "since")):
            for m, v in prom_vector(f"last_over_time({metric}[15m])"):
                if m.get("container") in rows:
                    rows[m["container"]][key] = v
        return {"type": "table", "group": "stack", "groups": {"mailcow": tr("{site} mail server", site=site()), "mailcow-insights": tr("Insights (app, logs, metrics, Grafana)")},
                "rows": sorted(rows.values(), key=lambda r: (r["stack"] != "mailcow", r["state"] == "running", r["container"])), "columns": [
            {"key": "container", "label": tr("Container")}, {"key": "state", "label": tr("State"), "pills": {"running": "pass", "stopped": "fail"}},
            {"key": "health", "label": tr("Health check"), "pills": {"healthy": "pass", "unhealthy": "fail"}},
            {"key": "since", "label": tr("Up since"), "unit": "since"}, {"key": "restarts", "label": tr("Restarts"), "numeric": True}]}
    b.add("full", containers, title=tr("Containers"), note=tr("Grouped by stack: the mail server's own containers on {site} "
                                                          "first, then the Insights stack.", site=site()))


BUILDERS = {
    "home": tab_home,
    "spam/held": tab_held, "spam/threats": tab_threats, "spam/stopped": tab_threats, "spam/filter": tab_filter, "spam/checks": tab_checks,
    "spam/teach": tab_teach,
    "mailboxes/all": tab_boxes, "mailboxes/growth": tab_growth,
    "domains/all": tab_domains, "domains/who": tab_who, "domains/why": tab_why,
    "flow/traffic": tab_traffic, "flow/delivery": tab_delivery, "flow/refused": tab_refused,
    "signins/in": tab_signins, "signins/tries": tab_attacks, "signins/blocked": tab_blocked,
    "server/status": tab_status, "server/services": tab_services, "server/load": tab_load,
    "account/safe": tab_safe, "account/in": tab_signins, "account/tries": tab_attacks,
}


def may_see(role, name):
    """Whether a page, or a page and its tab ("spam/held"), is in the menu of this role."""
    page, _, tab = name.partition("/")
    return any(page == p and tab in tabs.split() if tab else page == p and not tabs for p, tabs in MENU[role])


# ---------------------------------------------------------------- HTTP

_cache = {}
_answers = {}       # for reuse(), shared by all requests
POOL = ThreadPoolExecutor(16)


def build_view(name, scope, range_name):
    key = (name, range_name, i18n.current()) + scope.cache_key()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    reuse(_answers)
    w = Window(range_name)
    b = Builder()
    BUILDERS[name](scope, w, b)
    out = {"view": name, "range": range_name, "start": w.start, "end": w.end, "step": w.step,
           "generated": int(time.time()), "sections": b.run(POOL)}
    with _cache_lock:
        if len(_cache) > 500:
            _cache.clear()
        _cache[key] = (time.time(), out)
    return out


MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".json": "application/json"}
HOME = {"admin": "/admin/dashboard", "domainadmin": "/domainadmin/mailbox", "user": "/user"}


class Handler(BaseHTTPRequestHandler):
    server_version = "insights"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def address_string(self):
        h = getattr(self, "headers", None)
        return h.get("X-Real-IP", "-") if h else "-"

    def log_message(self, fmt_, *args):
        h = getattr(self, "headers", None)
        sys.stderr.write("%s %s\n" % (h.get("X-Insights-User", "-") if h else "-", fmt_ % args))

    def send(self, status, body, ctype="application/json", cache="no-store", csp=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, separators=(",", ":")).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", csp or
                         "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                         "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def static(self, name, status=200):
        # Looked up among the files that exist, so a name from the address never becomes a path.
        path = {x: os.path.join(STATIC, x) for x in os.listdir(STATIC)}.get(name)
        if not path:
            return self.send(404, {"error": "not found"})
        with open(path, "rb") as f:
            body = f.read()
        if name.endswith(".html"):
            # {{Text}} is translated here; {{LANG}} and the language files are for lang.js.
            files = {x: f"/insights/static/lang-{x}.json?v={int(os.path.getmtime(os.path.join(STATIC, f'lang-{x}.json')))}" for x in i18n.LANGS if x != "en"}
            fill = {"SITE": site(), "LANG": i18n.current(), "LANGS": json.dumps(i18n.LANGS), "FILES": json.dumps(files)}
            body = re.sub(r"\{\{([^{}]+(?:\{site\}[^{}]*)?)\}\}", lambda m: html.escape(fill.get(m.group(1)) or tr(m.group(1), site=site())), body.decode()).encode()
            # Version scripts and stylesheets by file time, so a deploy is not hidden behind the 5-minute cache.
            body = re.sub(rb'(/insights/static/([a-z0-9-]+\.(?:js|css)))"', lambda m: m.group(1) + b"?v=%d\"" % int(
                os.path.getmtime(os.path.join(STATIC, m.group(2).decode()))), body)
        self.send(status, body, MIME.get(os.path.splitext(name)[1], "application/octet-stream"),
                  "no-cache" if name.endswith(".html") else "max-age=300")

    def speak(self, path):
        """The language of the answer: the visitor's own choice, else the one of their session, else the site's."""
        login = (self.headers.get("X-Insights-User") or "").strip().lower()
        if login:
            return i18n.speak(notify.language(STORE, login, self.headers.get("X-Insights-Lang")))
        m = CLEANUP_RE.fullmatch(path) or MAIL_RE.fullmatch(path) or LINK_RE.fullmatch(path)
        if m:
            got = (cleanup.opened(STORE, m.group(1)) if m.re is CLEANUP_RE else notify.link_login(m.group(1)) if m.re is LINK_RE else None) or [""]
            if got[0]:
                return i18n.speak(notify.mail_language(STORE, got[0]))
        # Nobody we know: what the browser asks for.
        asks = [x.split(";")[0].strip()[:2].lower() for x in (self.headers.get("Accept-Language") or "").split(",")]
        i18n.speak(next((x for x in asks if x in i18n.LANGS), STORE.config()["lang"] if STORE else "en"))

    def do_HEAD(self):
        self.do_GET()

    def authentic(self):
        return bool(KEY) and hmac.compare_digest(self.headers.get("X-Insights-Key", ""), KEY)

    def do_GET(self):
        if not self.authentic():
            return self.send(403, {"error": "forbidden"})
        url = urllib.parse.urlsplit(self.path)
        path, args = url.path, dict(urllib.parse.parse_qsl(url.query))
        self.speak(path)

        if path == "/insights/signin":
            return self.static("signin.html", 401)
        if path == "/insights/signin/as":
            return self.static("signin-as.html", 403)
        if path == "/insights/signin/grafana":
            return self.static("signin-grafana.html", 403)
        if path.startswith("/insights/static/"):
            name = path[len("/insights/static/"):]
            if not name.endswith((".js", ".css", ".svg", ".json")):
                return self.send(404, {"error": "not found"})
            return self.static(name)

        m = CLEANUP_RE.fullmatch(path)
        if m:
            got = cleanup.opened(STORE, m.group(1))
            if not m.group(2):
                return self.static("cleanup.html", 200 if got else 403)
            return self.send(200, cleanup.review(STORE, *got)) if got else self.send(403, {"error": tr("This link is not valid.")})
        m = MAIL_RE.fullmatch(path)
        if m:
            page = notify.mail_page(STORE, m.group(1), m.group(2))
            return self.send(200, page, "text/html; charset=utf-8", csp=MAIL_CSP) if page else self.static("mail-expired.html", 404)
        m = LINK_RE.fullmatch(path)
        if m:
            return self.link_get(m.group(1), m.group(2) or "/", args)

        try:
            scope = Scope(self.headers, args.get("domain") or None)
        except Forbidden as e:
            if path.startswith("/insights/api/"):
                return self.send(403, {"error": str(e)})
            return self.static("signin.html", 403)

        if path == "/insights/":
            return self.static("index.html")
        if re.fullmatch(r"/insights/message/[a-f0-9]{64}", path):
            return self.static("message.html")
        if path == "/insights/api/quarantine":
            return self.send(200, quarantine_list(scope))
        m = re.fullmatch(r"/insights/api/message/([a-f0-9]{64})", path)
        if m:
            return self.message_api(scope, m.group(1))
        if path == "/insights/api/me":
            return self.send(200, {
                "user": scope.user, "role": scope.role, "home": HOME[scope.role],
                "domains": scope.selectable_domains(),
                "menu": menu(scope.role, () if not scope.personal or "cleanup" in STORE.config()["allow"]["user"] else ("clean/auto",)),
                "lang": i18n.current(), "ranges": list(RANGES), "homeCountry": HOME_COUNTRY, "site": site(),
            })
        if path == "/insights/api/counts":
            return self.send(200, menu_counts(scope))
        if path == "/insights/api/find":
            if scope.personal:
                return self.send(403, {"error": "not for mailbox users"})
            return self.send(200, {"mailboxes": sorted(m["username"] for m in mailboxes_in_scope(scope)), "domains": scope.selectable_domains()})
        if path == "/insights/api/notifications":
            return self.send(200, notifications_state(scope))
        if path == "/insights/api/senders":
            if scope.role != "admin":
                return self.send(403, {"error": tr("Only administrators can see this.")})
            return self.send(200, {**senders_state(), "me": scope.user})
        if path == "/insights/api/storage":
            if scope.role != "user":
                return self.send(403, {"error": tr("The storage overview is for mailbox users.")})
            return self.send(200, storage_state(scope))
        if path == "/insights/api/storage/jobs":
            if scope.role != "user":
                return self.send(403, {"error": tr("The storage overview is for mailbox users.")})
            return self.send(200, {"jobs": storage_jobs(scope), "now": int(time.time())})
        if path == "/insights/preview":
            kind = args.get("kind", "")
            if kind not in notify.KINDS:
                return self.send(404, {"error": "unknown notification"})
            over = {"every": args.get("every"), "what": args.get("what"), "level": args.get("level")}
            if (args.get("threshold") or "").isdigit():
                over["threshold"] = int(args["threshold"])
            reuse(_answers)
            if args.get("lang") in i18n.LANGS:
                i18n.speak(args["lang"])
            else:
                i18n.speak(notify.mail_language(STORE, scope.user))
            ctx = notify.context_for(STORE, scope.user, scope.role, scope.allowed, {kind: over})
            query = {k: v for k, v in args.items() if k in ("kind", "every", "what", "level", "threshold")}
            ctx.read_in = lambda lang: f"/insights/preview?{urllib.parse.urlencode({**query, 'lang': lang})}"
            try:
                page, _ = notify.preview_html(ctx, kind)
            except Exception as e:
                traceback.print_exc()
                return self.send(502, tr("Could not build the preview: {e}", e=e)[:300], "text/plain; charset=utf-8")
            return self.send(200, page, "text/html; charset=utf-8", csp=PREVIEW_CSP)
        if path == "/insights/api/mailbox":
            box, rng = (args.get("mailbox") or "").lower(), args.get("range", "7d")
            dom = box.split("@", 1)[1] if "@" in box else ""
            ok = EMAIL_RE.match(box) and rng in RANGES and (
                box == scope.user if scope.personal else (scope.allowed is None or dom in scope.allowed))
            if not ok:
                return self.send(403, {"error": "mailbox outside your scope"})
            w = Window(rng)
            try:
                return self.send(200, {"mailbox": box, "start": w.start, "step": w.step, "series": mailbox_history(w, box),
                                       **({"about": box_detail(scope, box)} if args.get("about") and not scope.personal else {})})
            except Exception as e:
                traceback.print_exc()
                return self.send(502, {"error": tr("could not load data: {e}", e=e)[:300]})
        if path == "/insights/api/domain":
            # Scope() has refused a domain the visitor does not manage; mailbox users have no page about domains.
            if scope.personal or not scope.domain:
                return self.send(403, {"error": "domain outside your scope"})
            try:
                about = domain_detail(scope, scope.domain)
                return self.send(200, about) if about else self.send(404, {"error": tr("Nothing is known about this domain yet.")})
            except Exception as e:
                traceback.print_exc()
                return self.send(502, {"error": tr("could not load data: {e}", e=e)[:300]})
        m = re.fullmatch(r"/insights/api/view/([a-z]+(?:/[a-z]+)?)", path)
        if m:
            name, rng = m.group(1), args.get("range", "7d")
            if not may_see(scope.role, name) or name not in BUILDERS or rng not in RANGES:
                return self.send(404, {"error": "unknown view or range"})
            try:
                return self.send(200, build_view(name, scope, rng))
            except Exception as e:
                traceback.print_exc()
                return self.send(502, {"error": tr("could not load data: {e}", e=e)[:300]})
        return self.send(404, {"error": "not found"})


    def message_api(self, scope, qhash):
        it = quarantined(scope, qhash)
        if not it:
            return self.send(404, {"error": tr("This message is not in quarantine any more, or not in a mailbox you can see.")})
        out = message_meta(it)
        out["preview"] = qrequest("preview", it["qhash"], scope.user, 12)
        return self.send(200, out)

    def link_get(self, token, rest, args):
        """The quarantine manager opened from an email link, without a mailcow session (nginx skips the sign-in check)."""
        try:
            scope = link_scope(token, args.get("domain") or None)
        except Forbidden as e:
            return self.send(403, {"error": str(e)})
        api = rest.startswith("/api/")
        if not scope:
            return self.send(403, {"error": tr("This link has expired.")}) if api else self.static("qlink-expired.html", 403)
        if rest == "/":
            return self.static("qlink.html")
        if re.fullmatch(r"/message/[a-f0-9]{64}", rest):
            return self.static("message.html")
        if rest == "/api/quarantine":
            return self.send(200, quarantine_list(scope))
        m = re.fullmatch(r"/api/message/([a-f0-9]{64})", rest)
        if m:
            return self.message_api(scope, m.group(1))
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        # Refusals below return before the body is read; close the connection so the unread body is not taken for
        # the next request on nginx's kept-alive upstream connection.
        self.close_connection = True
        if not self.authentic():
            return self.send(403, {"error": "forbidden"})
        # Cross-site pages cannot add this header or send JSON without a CORS preflight, which is never answered.
        origin = self.headers.get("Origin")
        if (self.headers.get("X-Insights-Csrf") != "1" or "application/json" not in (self.headers.get("Content-Type") or "")
                or (origin and origin != "https://" + (self.headers.get("Host") or ""))):
            return self.send(403, {"error": "request refused"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= 32768:
            return self.send(413, {"error": "request too large"})
        raw = self.rfile.read(length)
        self.close_connection = False
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, RecursionError):
            return self.send(400, {"error": "invalid JSON"})
        path = urllib.parse.urlsplit(self.path).path
        self.speak(path)
        m = CLEANUP_RE.fullmatch(path)
        if m:
            got, cats = cleanup.opened(STORE, m.group(1)), body.get("cats")
            if not got or not got[1] or not isinstance(cats, list):
                return self.send(403, {"error": tr("This link has expired. A newer email took its place, or the cleanup was "
                                                   "changed.")})
            res = cleanup.answer(STORE, *got, cats)
            return self.send(200, {**cleanup.review(STORE, *cleanup.opened(STORE, m.group(1))), **({} if res["ok"] else {"error": res["error"]})})
        m = MAIL_RE.fullmatch(path)
        if m:
            got = notify.mail_opened(STORE, m.group(1))
            if not got or body.get("lang") not in i18n.LANGS:
                return self.send(403, {"error": tr("This link has expired.")})
            STORE.set_language(got["login"], body["lang"])
            return self.send(200, {"ok": True})
        m = LINK_RE.fullmatch(path)
        if m:
            scope = link_scope(m.group(1))
            if not scope:
                return self.send(403, {"error": tr("This link has expired. Sign in to manage your quarantine.")})
            if m.group(2) != "/api/quarantine/action":
                return self.send(404, {"error": "not found"})
            try:
                return self.send(200, quarantine_action(scope, body))
            except ValueError as e:
                return self.send(400, {"error": str(e)})
        try:
            scope = Scope(self.headers)
        except Forbidden as e:
            return self.send(403, {"error": str(e)})
        try:
            if path == "/insights/api/notifications":
                return self.send(200, save_prefs(scope, body))
            if path == "/insights/api/language":
                if body.get("lang") not in i18n.LANGS:
                    raise ValueError("Unknown language.")
                STORE.set_language(scope.user, body["lang"])
                return self.send(200, {"ok": True, "lang": body["lang"], "mails": notify.gets_mail(STORE, scope.user, scope.role)})
            if path == "/insights/api/quarantine/action":
                return self.send(200, quarantine_action(scope, body))
            if path == "/insights/api/senders":
                if scope.role != "admin":
                    return self.send(403, {"error": tr("Only administrators can change this.")})
                return self.send(200, choose_sender(scope, body))
            if path == "/insights/api/storage/action":
                if scope.role != "user":
                    return self.send(403, {"error": tr("The storage overview is for mailbox users.")})
                return self.send(200, storage_action(scope, body))
            if path == "/insights/api/storage/cleanup":
                if scope.role != "user":
                    return self.send(403, {"error": tr("Only the owner of a mailbox can choose this.")})
                if body.get("now"):
                    if not cleanup.choice(STORE, scope.user)["on"]:
                        raise ValueError(tr("Turn on regular cleanup first."))
                    STORE.put(f"cleanup-now:{scope.user}", int(time.time()))
                else:
                    cleanup.save(STORE, scope.user, body)
                return self.send(200, storage_state(scope))
            if path == "/insights/api/notifications/test":
                kind = body.get("kind")
                state = notifications_state(scope)
                if kind not in state["allowed"]:
                    return self.send(400, {"error": tr("This notification is not available to you.")})
                if not state["email"]:
                    return self.send(400, {"error": tr("Save a delivery address first.")})
                if not STORE.queue_test(scope.user, kind):
                    return self.send(429, {"error": tr("That is a lot of test emails. Wait a few minutes and try again.")})
                return self.send(202, {"queued": True})
            if path == "/insights/api/notifications/config":
                if scope.role != "admin":
                    return self.send(403, {"error": tr("Only administrators can change this.")})
                STORE.set_config(notify.clean_config(body, STORE.config()))
                return self.send(200, notifications_state(scope))
        except ValueError as e:
            return self.send(400, {"error": str(e)})
        return self.send(404, {"error": "not found"})


# ---------------------------------------------------------------- quarantine messages

QACTIONS, QRESULTS = "/data/qactions", "/data/qresults"   # answered on the host by mailcow-insights-qactions


def qrequest(action, qhash, user, wait):
    """qhash is one hash for a preview, or a list of up to 25 for release, delete and learn."""
    """Asks the host for a quarantined message (preview) or to learn it as spam; the app has no database access."""
    rid = secrets.token_hex(16)
    tmp, req, res = f"{QACTIONS}/{rid}.tmp", f"{QACTIONS}/{rid}.req", f"{QRESULTS}/{rid}.res"
    with open(tmp, "w") as f:
        json.dump({"action": action, ("qhashes" if isinstance(qhash, list) else "qhash"): qhash, "user": user, "time": time.time()}, f)
    os.replace(tmp, req)
    until = time.time() + wait
    while time.time() < until:
        if os.path.exists(res):
            with open(res) as f:
                out = json.load(f)
            os.remove(res)
            return out
        time.sleep(0.15)
    try:
        os.remove(req)
    except OSError:
        pass
    return {"ok": False, "error": tr("The server did not answer in time. Is mailcow-insights-qactions.path enabled?")}


DONE = {}  # qhash -> when it was released/deleted here; the once-a-minute export still lists it for a while
DONE_LOCK = threading.Lock()


def recently_done(qhash):
    with DONE_LOCK:
        now = time.time()
        for h in [h for h, t in DONE.items() if now - t > 300]:
            del DONE[h]
        return qhash in DONE


def quarantined(scope, qhash):
    if not notify.QHASH_RE.fullmatch(qhash or "") or recently_done(qhash):
        return None
    return next((it for it in quarantine_in_scope(scope) if it.get("qhash") == qhash), None)


CLEANUP_RE = re.compile(r"/insights/q/cleanup/([A-Za-z0-9_-]+\.[0-9a-f]+\.[A-Za-z0-9_-]+)(/api)?")     # the button in a cleanup email
MAIL_RE = re.compile(r"/insights/q/mail/([0-9a-f]{32}\.[A-Za-z0-9_-]+)/([a-z]{2})")       # an email in another language
LINK_RE = re.compile(r"/insights/q/([A-Za-z0-9_-]+\.[0-9a-f]+\.[A-Za-z0-9_-]+)(/.*)?")


def link_scope(token, domain=None):
    """Scope for a no-sign-in quarantine link of a mailbox, or None if the link is invalid, expired or revoked."""
    got = notify.link_login(token)
    if not got:
        return None
    login, expires = got
    ident = notify.identity(login)
    if not ident:
        return None
    role, doms = ident
    if role != "user":      # sent before these links asked administrators to sign in: they opened everybody's held mail
        return None
    scope = Scope({"X-Insights-User": login, "X-Insights-Role": role, "X-Insights-Domains": ",".join(doms or [])}, domain)
    scope.link_expires = expires
    return scope


def quarantine_list(scope):
    d = notify.directory()
    out, items = [], quarantine_in_scope(scope)
    look = advice.review(items, lambda a: notify.spam_levels(a, d), notify.quarantine())
    for it in sorted(items, key=lambda it: -it["created"]):
        if not notify.QHASH_RE.fullmatch(it.get("qhash") or "") or recently_done(it["qhash"]):
            continue
        levels = notify.spam_levels(it["rcpt"], d)
        level, why = notify.danger(it, levels)
        out.append({"qhash": it["qhash"], "subject": it["subject"], "from": it["sender"], "to": it["rcpt"],
                    "created": it["created"], "score": round(float(it["score"] or 0), 2), "held": it["action"] == "reject",
                    "levels": list(levels), "danger": level, "dangerWhy": why, "look": look.get(it["id"], "")})
    return {"items": out[:2000], "personal": scope.personal, "site": site(), "login": scope.user, "role": scope.role,
            "domains": scope.selectable_domains(), "expires": getattr(scope, "link_expires", None),
            "exported": int(os.path.getmtime(notify.QUARANTINE_FILE)) if os.path.exists(notify.QUARANTINE_FILE) else 0}


def quarantine_action(scope, body):
    action, hashes = body.get("action"), body.get("qhashes")
    if action not in ("release", "delete", "learn") or not isinstance(hashes, list) or not 0 < len(hashes) <= 25:
        raise ValueError(tr("Choose an action and up to 25 messages."))
    mine = [h for h in dict.fromkeys(hashes) if isinstance(h, str) and quarantined(scope, h)]
    results = {h: {"ok": False, "gone": True, "error": tr("Not in quarantine any more, or not in a mailbox you can manage.")}
               for h in hashes if h not in mine}
    if mine:
        out = qrequest(action, mine, scope.user, 20 + 8 * len(mine))
        if "results" not in out:
            raise ValueError(known(out.get("error")) or tr("The request failed."))
        results.update({h: {**r, "error": known(r["error"])} if r.get("error") else r for h, r in out["results"].items()})
        with DONE_LOCK:
            for h, r in out["results"].items():
                if r.get("ok") or r.get("gone"):
                    DONE[h] = time.time()
    return {"results": results}


def message_meta(it):
    levels = notify.spam_levels(it["rcpt"])
    level, why = notify.danger(it, levels)
    return {"qhash": it["qhash"], "subject": it["subject"], "from": it["sender"], "to": it["rcpt"], "created": it["created"],
            "score": round(float(it["score"] or 0), 2), "held": it["action"] == "reject", "levels": list(levels),
            "danger": level, "dangerWhy": why, "site": site(),
            "symbols": [{"name": n_, "score": v, "label": symbol_text(n_, "")}
                        for n_, v in it.get("symbols") or []]}


# ---------------------------------------------------------------- sender types (administrators)

SENDERS, SENDERS_CHOSEN = "/data/senders.json", "/data/senders-chosen.json"   # kept by sender_types.py / written here
SENDERS_LOCK = threading.Lock()


def read_json(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def menu_counts(s):
    """The numbers in the menu and on the tabs: {"page" or "page/tab": number}. A page's own number is what waits for a look."""
    held, look = worth_a_look(s, 86400 * 400)
    out = {"spam": look, "spam/held": held}
    if not s.personal:
        out["mailboxes/all"] = len(mailboxes_in_scope(s))
        out["domains/all"] = len([d for d in notify.directory()["domains"] if d["active"] and (s.domains is None or d["domain"] in s.domains)])
    if s.role == "admin":       # the same rule as "To review" in senders.js
        known, chosen, since = read_json(SENDERS).get("domains", {}), read_json(SENDERS_CHOSEN), time.time() - 30 * 86400
        out["types"] = sum(1 for name, x in known.items() if name not in chosen and x.get("status", "unknown") in ("unsure", "unknown") and x.get("last", 0) >= since)
    return out


def senders_state():
    """Every known sender domain with its kind of business, the signs behind it, and what an administrator chose."""
    d, chosen = read_json(SENDERS), read_json(SENDERS_CHOSEN)
    rows = [{"domain": name, "name": x.get("name", ""), "type": x.get("type", ""), "status": x.get("status", "unknown"),
             "messages": x.get("messages", 0), "mailboxes": x.get("mailboxes", 0), "checked": x.get("checked", 0),
             "error": x.get("error", ""), "why": [[e[0], e[1], e[3]] for e in x.get("evidence", [])],
             "next": x.get("next", 0), "last": x.get("last", 0), "recent": x.get("recent", 0), "cats": x.get("cats", {}),
             "moves": x.get("moves", {}), "points": x.get("points", []), "from": x.get("from", []), "says": x.get("says", {}),
             "chosen": chosen.get(name, {}).get("type", ""), "by": chosen.get(name, {}).get("by", ""), "at": chosen.get(name, {}).get("at", 0)}
            for name, x in d.get("domains", {}).items()]
    rows += [{"domain": name, "name": "", "type": "", "status": "unknown", "messages": 0, "mailboxes": 0, "checked": 0, "error": "",
              "why": [], "next": 0, "last": 0, "recent": 0, "cats": {}, "moves": {}, "points": [], "from": [], "says": {},
              "chosen": x["type"], "by": x.get("by", ""), "at": x.get("at", 0)} for name, x in chosen.items() if name not in d.get("domains", {})]
    return {"updated": d.get("updated", 0), "types": {k: tr(v) for k, v in d.get("types", {}).items()}, "domains": rows, "now": int(time.time())}


def is_domain(name):
    """At least two labels of a-z, 0-9 and -, the last one of letters only."""
    labels = name.split(".")
    return (4 <= len(name) <= 253 and len(labels) > 1 and set(name) <= set("abcdefghijklmnopqrstuvwxyz0123456789-.")
            and all(1 <= len(x) <= 63 and x[0] != "-" and x[-1] != "-" for x in labels)
            and len(labels[-1]) > 1 and labels[-1].isalpha())


def choose_sender(scope, body):
    """An administrator's own type for a domain; an empty type hands it back to the automatic answer."""
    domain, kind = str(body.get("domain") or "").strip().lower(), body.get("type")
    if not is_domain(domain):
        raise ValueError(tr("That is not a domain name."))
    if not isinstance(kind, str) or kind and kind not in read_json(SENDERS).get("types", {}):
        raise ValueError(tr("Unknown type."))
    with SENDERS_LOCK:
        # A file that cannot be read must not be replaced by an almost empty one.
        chosen = {}
        if os.path.exists(SENDERS_CHOSEN):
            with open(SENDERS_CHOSEN) as f:
                chosen = json.load(f)
        if kind:
            chosen[domain] = {"type": kind, "by": scope.user, "at": int(time.time())}
        else:
            chosen.pop(domain, None)
        with open(SENDERS_CHOSEN + ".tmp", "w") as f:
            json.dump(chosen, f, separators=(",", ":"))
        os.replace(SENDERS_CHOSEN + ".tmp", SENDERS_CHOSEN)
    return {"ok": True}


# ---------------------------------------------------------------- storage and cleanup (users)

MSUMMARY = "/data/mailbox"   # written by mailcow-insights-mailbox


def storage_jobs(scope):
    """The signed-in user's clean-ups, newest first; the queue itself is kept by mailbox_actions."""
    return cleanup.told(cleanup.jobs(scope.user))


def storage_state(scope):
    key = hashlib.sha256(scope.user.encode()).hexdigest()[:32]
    try:
        with open(f"{MSUMMARY}/{key}.json") as f:
            summary = json.load(f)
    except (OSError, ValueError):
        summary = None
    mb = notify.mailbox(scope.user) or {}
    return {"summary": summary, "quota": mb.get("quota", 0), "used": mb.get("used", 0), "messages": mb.get("messages", 0),
            "site": site(), "now": int(time.time()), "jobs": storage_jobs(scope),
            "cleanup": cleanup.state(STORE, scope.user, summary)}


def storage_action(scope, body):
    action = body.get("action")
    req = {"action": action, "user": scope.user}
    if action == "trash":
        items = body.get("items")
        if not isinstance(items, list) or not 0 < len(items) <= 500:
            raise ValueError(tr("Choose up to 500 messages."))
        req["items"] = [{"folder": str(it.get("folder"))[:300], "uid": it.get("uid")} for it in items if isinstance(it, dict)]
    elif action in ("explore", "trash_match"):
        # What the page is narrowed to; checked by mailbox_actions.
        req.update({k: body.get(k) for k in ("cat", "year", "upto", "days")})
        req["folder"] = str(body["folder"])[:300] if body.get("folder") is not None else None
        if action == "trash_match":
            req["key"] = str(body["key"])[:220] if body.get("key") is not None else None
            req["only"], req["newest"] = body.get("only"), body.get("newest")
    elif action in ("empty", "merge"):
        req["folder"], req["newest"] = str(body.get("folder") or "")[:300], body.get("newest")
    elif action == "count":
        req["skip"] = body.get("skip")
    elif action == "senders":
        req["cats"] = body.get("cats")
    elif action in ("cancel", "retry", "confirm", "restore", "moved"):
        req["id"] = str(body.get("id") or "")[:32]
        if action == "restore" and body.get("from") is not None:      # some senders only; checked by mailbox_actions
            if not isinstance(body["from"], list) or not 0 < len(body["from"]) <= 500:
                raise ValueError(tr("Choose up to 500 senders."))
            req["from"] = [str(k)[:220] for k in body["from"]]
    elif action == "set_category":
        req["key"], req["cat"] = str(body.get("key") or "")[:220], str(body.get("cat") or "")[:20]
    elif action != "rescan":
        raise ValueError(tr("Unknown action."))
    out = cleanup.request(req, 100)
    for k in ("message", "error"):
        if out and out.get(k):
            out[k] = known(out[k])
    if out is None:
        return {"ok": True, "pending": True, "message": tr("Still working on it. The overview updates when it is done; reload "
                                                           "in a minute.")}
    if action in ("set_category", "rescan"):
        out["state"] = storage_state(scope)
    elif action not in ("explore", "count", "senders", "moved"):
        out["jobs"] = storage_jobs(scope)      # clean-ups are queued; the page follows them in the log
    return out


# ---------------------------------------------------------------- notification settings

def notifications_state(scope):
    cfg = STORE.config()
    saved = STORE.prefs(scope.user)
    d = notify.directory()
    alive = STORE.get("notifier:alive") or 0
    out = {
        "role": scope.role, "login": scope.user,
        "email": notify.recipient(scope.user, scope.role, saved), "emailFixed": scope.role == "user",
        "saved": bool(saved), "usingDefaults": scope.role == "user" and not saved,
        "allowed": [k for k in cfg["allow"].get(scope.role, []) if k in notify.ROLE_KINDS[scope.role]],
        "roleKinds": notify.ROLE_KINDS,
        "prefs": notify.effective(scope.user, scope.role, cfg, saved),
        "options": {"threshold": notify.THRESHOLDS, "quarantineEvery": notify.QUARANTINE_EVERY,
                    "quarantineWhat": notify.QUARANTINE_WHAT, "statsEvery": notify.STATS_EVERY, "alertLevels": notify.ALERT_LEVELS},
        "schedule": {"tz": cfg["tz"], "hour": cfg["hour"]},
        "sender": notify.sender(cfg),
        "log": STORE.recent(scope.user, 15),
        "notifierRunning": time.time() - alive < 120,
        "exportAge": int(time.time() - d.get("generated", 0)) if d.get("generated") else None,
    }
    if scope.role == "user":
        mb = notify.mailbox(scope.user, d)
        out["mailcowQuarantine"] = mb["mailcow_quarantine"] if mb else None
    if scope.role == "admin":
        out["config"] = cfg
        out["defaultSender"] = notify.default_from(d)
        out["senderDomains"] = [x["domain"] for x in d["domains"] if x["active"]]
        out["timezones"] = notify.timezones()
        out["langs"] = i18n.LANGS
        out["subscribers"] = subscriber_counts(cfg, d)
        out["recentAll"] = STORE.recent(None, 25)
    return out


def subscriber_counts(cfg, d):
    counts = {r: {k: 0 for k in notify.KINDS} for r in notify.ROLES}
    saved = STORE.all_prefs()
    logins = set(saved) | {m["username"] for m in d["mailboxes"] if m["active"]}
    for login in logins:
        ident = notify.identity(login, d)
        if not ident:
            continue
        role = ident[0]
        if not notify.recipient(login, role, saved.get(login)):
            continue
        for k, p in notify.effective(login, role, cfg, saved.get(login)).items():
            counts[role][k] += 1 if p["on"] else 0
    return counts


def save_prefs(scope, body):
    cfg = STORE.config()
    saved = STORE.prefs(scope.user)
    if saved:
        current = saved["data"]
    else:
        current = cfg["defaults"] if scope.role == "user" else notify.DEFAULT_PREFS
    data = notify.clean_prefs(body.get("prefs"), current)
    email = (saved or {}).get("email", "")
    if scope.role != "user" and "email" in body:
        email = str(body.get("email") or "").strip().lower()
        if email and not notify.EMAIL_RE.match(email):
            raise ValueError(tr("That is not a valid email address."))
    STORE.set_prefs(scope.user, scope.role, "" if scope.role == "user" else email, data)
    return notifications_state(scope)


# Alpine gives a thread so little stack that deeply nested JSON would end the whole program instead of being refused.
threading.stack_size(8 * 1024 * 1024)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128        # a page asks for about ten files at once; Python's own 5 turned some away

    def get_request(self):
        conn, _ = self.socket.accept()
        return conn, ("-", 0)


def main():
    global STORE
    if not KEY:
        sys.exit("the shared key is empty")
    STORE = notify.Store()
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    old = os.umask(0o111)
    srv = Server(SOCKET, Handler)
    os.umask(old)
    print(f"insights listening on {SOCKET}", flush=True)
    srv.serve_forever()


notify.bind(sys.modules[__name__])

if __name__ == "__main__":
    main()
