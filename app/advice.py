"""What Insights suggests to people, worked out once and used everywhere: the "At a glance" card, the quarantine page and
the notification emails all take their suggestions from here (and from attention() in server.py, which collects them),
so they never disagree.

  held mail   which quarantined messages are worth a look, and which repeat the same spam
  storage     how much room a mailbox can make, and how
  accounts    how well a login is protected, and the next thing to set up

Plain functions over the collectors' exports; nothing here asks mailcow or sends anything.
"""
import re
import time
import urllib.parse

import i18n
from i18n import Pairs, digits, fnum, low1, tr

DAY = 86400
MIB = 1024 ** 2


# ---------------------------------------------------------------- wording

def n(v):
    text = f"{int(round(v or 0)):,}"
    return text.replace(",", " ") if i18n.current() == "en" else digits(text)


def size(v):
    """Binary units with one decimal, matching mailcow's own display."""
    v = float(v or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(v) < 1024 or unit == "TiB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{fnum(v, '.1f')} {unit}"
        v /= 1024


def many(count, word, words=None):
    return f"{n(count)} {tr(word if count == 1 else words or word + 's')}"


def listing(parts):
    parts = list(parts)
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + tr(" and ") + parts[-1] if parts else ""


def span(seconds):
    """3 days, 5 weeks, 14 months, 3 years: rounded down, for things that happened or will happen."""
    d = seconds / DAY
    if d < 1:
        return tr("less than a day")
    if d < 21:
        return many(int(d), "day")
    if d < 60:
        return many(int(d // 7), "week")
    if d < 730:
        return many(int(d // 30.44), "month")
    return many(int(d // 365.25), "year")


# ---------------------------------------------------------------- held mail

# The sender's own domain says this message is not from it.
FAKED = {"DMARC_POLICY_REJECT", "DMARC_POLICY_QUARANTINE", "R_SPF_FAIL", "VIOLATED_DIRECT_SPF"}
NEAR = 3    # points over the mailbox's held level that still count as "just over"


def subject_key(subject):
    """The same for repeated spam that only changes numbers and punctuation."""
    return re.sub(r"[\W\d_]+", "", (subject or "").lower())


def review(items, levels, everything=()):
    """{id: reason or ""} for every held message: the reason it is worth a look, or "" when it is almost certainly spam.

    Worth a look is mail without a virus, phishing or a faked sender that the mailbox has had mail from before, or that
    provably comes from the domain it names, or that is just over the limit and came only once. It is a reason to
    preview a message, never proof that it is genuine. `items` should be everything in quarantine for these mailboxes,
    so that repeats are recognised; levels(address) gives a mailbox's (junk, held) scores. `everything` is the whole
    server's quarantine: the same subject from different domains is a campaign, also when each mailbox got it once."""
    seen, domains = {}, {}
    for it in everything or items:
        if it["action"] == "reject":
            domains.setdefault(subject_key(it["subject"]), set()).add(it["sender"].lower().rsplit("@", 1)[-1])
    held = [it for it in items if it["action"] == "reject"]
    for it in held:
        key = (it["rcpt"], subject_key(it["subject"]))
        seen[key] = seen.get(key, 0) + 1
    out = {}
    for it in held:
        names = {s[0] for s in it.get("symbols") or []}
        limit = levels(it["rcpt"])[1]
        score, key = float(it.get("score") or 0), subject_key(it["subject"])
        why = ""
        if not it.get("flags") and not names & FAKED:
            if it.get("known"):
                why = tr("There is earlier mail from this sender in the mailbox")
            elif "DMARC_POLICY_ALLOW" in names:
                why = tr("It really comes from the domain it names")
            elif score < limit + NEAR and not (key and (seen[it["rcpt"], key] > 1 or len(domains.get(key, ())) > 1)):
                why = tr("Just over the spam limit ({score} of {limit})", score=fnum(score, ".1f"), limit=fnum(limit, "g"))
        out[it["id"]] = why
    return out


def campaigns(items):
    """Messages with the same subject together, most first: [{"subject", "items", "mailboxes"}]."""
    groups = {}
    for it in items:
        groups.setdefault(subject_key(it["subject"]) or it["id"], []).append(it)
    out = [{"subject": max(g, key=lambda it: it["created"])["subject"], "items": g, "mailboxes": len({it["rcpt"] for it in g})}
           for g in groups.values()]
    return sorted(out, key=lambda c: (-c["mailboxes"], -len(c["items"])))


# ---------------------------------------------------------------- storage

CATEGORIES = Pairs([("primary", "Primary"), ("transactions", "Transactions"), ("updates", "Updates"), ("promotions", "Promotions"),
              ("social", "Social")])
CLEAR_AFTER = 365   # days; what the emails suggest moving to Trash


def storage_link(show, **more):
    """Clean up with these messages already chosen (read by storage.js)."""
    return "clean&" + urllib.parse.urlencode({"tab": "tips" if show == "empty" else "browse", "show": show, **more})


def room(summary):
    """{"free": bytes, "ways": [...], "look": [...]}: what can go without much thought, largest first, and what is worth
    going through by hand (not counted as free, because it may well be worth keeping)."""
    out = {"free": 0, "ways": [], "look": []}
    if not summary:
        return out
    for f in summary.get("folders", []):
        if f.get("kind") in ("trash", "junk") and f.get("messages") and f.get("bytes", 0) >= MIB:
            note = tr("deleted for good") if f["kind"] == "trash" else tr("have a quick look for genuine mail first")
            out["ways"].append({"key": f["kind"], "title": tr("Empty {name}", name=f['name']), "detail": f"{many(f['messages'], 'message')}, {note}",
                                "bytes": f["bytes"], "action": tr("Open"), "link": storage_link("empty", name=f["name"])})
    old = summary.get("olderThanYear") or {}
    for cat, name in (("promotions", tr("Promotions")), ("updates", tr("Updates")), ("social", tr("Social mail"))):
        o = old.get(cat) or {}
        if o.get("bytes", 0) >= MIB:
            out["ways"].append({"key": cat, "title": tr("{name} older than 1 year", name=name), "detail": many(o["messages"], "message"),
                                "bytes": o["bytes"], "action": tr("Show them"), "link": storage_link(cat, age=CLEAR_AFTER)})
    big = next((x for x in summary.get("sizes", []) if x.get("label") == "Over 10 MiB"), None)
    if big and big.get("messages"):
        out["look"].append({"key": "large", "title": tr("Messages over 10 MiB"),
                            "detail": tr("{big}, save the attachments you need first", big=many(big['messages'], 'message')),
                            "bytes": big["bytes"], "action": tr("Show them"), "link": storage_link("large")})
    out["ways"].sort(key=lambda w: -w["bytes"])
    out["free"] = sum(w["bytes"] for w in out["ways"])
    return out


def rarely_opened(summary):
    """Newsletters that still arrive and are hardly ever opened (Clean up uses the same rule)."""
    return sorted((x for x in (summary or {}).get("senders", [])
                   if x.get("newsletter") and x["messages"] >= 10 and x["unread"] / x["messages"] >= 0.8 and x.get("last90")),
                  key=lambda x: -x["last90"])


def growth(summary, start, end):
    """{category or folder kind: bytes gained} between two moments, or None without comparable sizes near both."""
    days = (summary or {}).get("history") or []

    def near(ts):
        want = [time.strftime("%Y-%m-%d", time.gmtime(ts + d * DAY)) for d in (0, -1, 1, -2, 2)]
        return next((x for w in want for x in days if x["day"] == w), None)
    a, b = near(start), near(end)
    if not a or not b or a["day"] >= b["day"] or a.get("rules") != b.get("rules"):
        return None
    keys = (set(a) | set(b)) - {"day", "rules"}
    return {k: b.get(k, 0) - a.get(k, 0) for k in keys}


# ---------------------------------------------------------------- accounts

PASSWORD_DAYS = 90              # suggest a new password after this, when it is all that protects the account
PASSWORD_DAYS_PROTECTED = 365   # and after this with two-factor login or a passkey


def protected(a):
    return bool(a.get("tfa") or a.get("passkey"))


def password_age(a, now=None):
    """(seconds, exact): since the last change, or since the mailbox was made when no change is on record."""
    now = now or time.time()
    if a.get("password"):
        return max(0, now - a["password"]), True
    return (max(0, now - a["created"]) if a.get("created") else None), False


def password_old(a, now=None):
    age, _ = password_age(a, now)
    return age is None or age > (PASSWORD_DAYS_PROTECTED if protected(a) else PASSWORD_DAYS) * DAY


def password_text(a, now=None):
    age, exact = password_age(a, now)
    if exact:
        return tr("Last changed {span} ago", span=span(age))
    return tr("No change on record in {span}", span=span(age)) if age else tr("No change on record")


def account_steps(a, url, guesses=0, now=None):
    """What makes a mailbox login safer, in the order worth doing: [{"key", "title", "detail", "done", "action", "url"}].
    Empty when the password is kept somewhere else (LDAP or an identity provider), where none of this can be set up."""
    if not a or not a.get("local"):
        return []
    tried = tr(". Someone tried {guesses} wrong passwords in the last 30 days", guesses=n(guesses)) if guesses >= 100 and not protected(a) else ""
    out = [
        {"key": "tfa", "title": tr("Two-factor login"), "todo": tr("Turn on two-factor login"), "done": bool(a.get("tfa")), "action": tr("Turn on"),
         "detail": tr("On") if a.get("tfa") else tr("Keeps others out even if they learn your password{tried}", tried=tried)},
        {"key": "passkey", "title": tr("Passkey"), "todo": tr("Add a passkey"), "done": bool(a.get("passkey")), "action": tr("Add one"),
         "detail": tr("Added") if a.get("passkey") else tr("Sign in with your fingerprint, face or a security key instead of the "
                                                       "password")},
        {"key": "password", "title": tr("Password changed in the last year") if protected(a) else tr("Password changed in the last 3 months"), "todo": tr("Change your password"), "done": not password_old(a, now),
         "action": tr("Change it"), "detail": password_text(a, now) + ("" if not password_old(a, now) else tr(". Use a long one that you use nowhere else"))},
    ]
    if a.get("recovery") or a.get("can_recover"):
        out.append({"key": "recovery", "title": tr("Recovery address"), "todo": tr("Add a recovery address"), "done": bool(a.get("recovery")),
                    "action": tr("Add it"), "detail": tr("Added") if a.get("recovery") else tr("So you can get back in if you forget your password")})
    return [{**s, "url": url} for s in out]


def account_summary(mailboxes, now=None):
    """(mailboxes whose login is kept here, those with only a password, those with an old password)"""
    mine = [m for m in mailboxes if (m.get("account") or {}).get("local")]
    return mine, [m for m in mine if not protected(m["account"])], [m for m in mine if password_old(m["account"], now)]
