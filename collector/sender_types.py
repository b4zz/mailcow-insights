#!/usr/bin/env python3
"""Keeps the list of what kind of business owns each sender's domain (shop, bank, news ...), which the Clean up page uses
to sort mail into categories more precisely: a shop's automatic mail is mostly offers, a bank's mostly notices.

Runs every night. It counts which domains send mail to this server (from the mailbox caches), has sender_lookup.py look
up the new ones and those not checked for a while, and turns the signs found into an answer. Each sign gives points
to one or more types; the type with the most points wins when it has enough of them and a clear lead.

Only a domain that sends to at least two mailboxes is looked up, so nothing is asked about mail one person gets.

  data/insights/senders.json          the list, written here and shown to administrators on the Sender types page
  data/insights/senders-chosen.json   types an administrator chose there, written by the app; they beat the list
"""
import glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mailbox_scan as ms  # noqa: E402
import safe_files as sf  # noqa: E402
import sender_lookup as sl  # noqa: E402

PER_NIGHT = 300
MIN_MAILBOXES = 2
NOBODY = 65534
DAY = 86400
AGAIN = {"sure": 180, "unsure": 60, "unknown": 60, "failed": 14}      # days until a domain is looked up again

TYPES = {
    "shop": "Shop", "marketplace": "Marketplace", "news": "News and media", "bank": "Bank and finance",
    "insurance": "Insurance and pension", "authority": "Public authority", "utility": "Energy and water", "telecom": "Telecom",
    "travel": "Travel and transport", "software": "Software and online services", "social": "Social network",
    "nonprofit": "Association or charity", "education": "Education", "health": "Health", "entertainment": "Entertainment",
    "logistics": "Post and parcels", "realestate": "Homes and property", "food": "Restaurants and food",
    "leisure": "Leisure and sport", "industry": "Manufacturing and building", "services": "Professional and local services",
    "personal": "Personal mail (Gmail and the like)", "platform": "Sends mail for others", "other": "Other business",
}

# Points per sign. Groups first: SAYS_BANK gives 4 points to bank, and so on.
GROUPS = {"LIST_": 20, "SAYS_": 4, "BODY_": 2, "WIKIDATA_": 4, "WIKIPEDIA_": 4, "EARLIER_": 4}
POINTS = {
    "DOMAIN_GOV": {"authority": 6}, "DOMAIN_EDU": {"education": 4},
    # schema.org markup on the homepage: the site's own statement of what it is
    "SCHEMA_STORE": {"shop": 4}, "SCHEMA_PRODUCT": {"shop": 2}, "SCHEMA_NEWS": {"news": 4}, "SCHEMA_ARTICLE": {"news": 1},
    "SCHEMA_BANK": {"bank": 4}, "SCHEMA_INSURANCE": {"insurance": 4}, "SCHEMA_GOV": {"authority": 4}, "SCHEMA_TRAVEL": {"travel": 3},
    "SCHEMA_SOFTWARE": {"software": 2}, "SCHEMA_EDUCATION": {"education": 4}, "SCHEMA_NONPROFIT": {"nonprofit": 4},
    "SCHEMA_HEALTH": {"health": 4}, "SCHEMA_ENTERTAINMENT": {"entertainment": 3}, "OG_PRODUCT": {"shop": 2}, "OG_ARTICLE": {"news": 1},
    # how the homepage behaves; telecoms and energy companies have a basket too
    "SITE_CART": {"shop": 2, "news": -1}, "SITE_PRICES": {"shop": 1}, "SITE_GOODS": {"shop": 2}, "SHOP_OF": {"shop": 4},
    "PLANS_TELECOM": {"telecom": 3, "shop": -2}, "PLANS_UTILITY": {"utility": 3, "shop": -2}, "SITE_SUBSCRIPTION": {"shop": -1.5},
    "SITE_BYLINES": {"news": 2, "shop": -1},
    # words in the homepage's title and description
    "TEXT_SHOP": {"shop": 1.5}, "TEXT_NEWS": {"news": 1.5}, "TEXT_BANK": {"bank": 1.5}, "TEXT_INSURANCE": {"insurance": 2},
    "TEXT_TRAVEL": {"travel": 1.5}, "TEXT_SOFTWARE": {"software": 1}, "TEXT_TELECOM": {"telecom": 2.5}, "TEXT_UTILITY": {"utility": 2.5},
    "TEXT_NONPROFIT": {"nonprofit": 1.5}, "TEXT_EDUCATION": {"education": 1.5}, "TEXT_HEALTH": {"health": 1.5},
    "TEXT_ENTERTAINMENT": {"entertainment": 1.5},
    "SAYS_TOOL": {"software": 2},           # "ordering system for restaurants": software, whatever trade it names
}
TRUST = {"website": 0.9, "wikidata": 0.85, "wikipedia": 0.7}       # Wikipedia alone (at most 2.8 points) is never enough to be sure
ENOUGH, LEAD, SOME = 3.0, 0.25, 1.5         # points to be sure, lead over the runner-up, points to be worth a look


def points(rule):
    if rule in POINTS:
        return POINTS[rule]
    for group, p in GROUPS.items():
        kind = rule[len(group):].lower()
        if rule.startswith(group) and kind in TYPES:
            return {kind: p}
    return {}


def judge(evidence):
    """-> (type or "", how sure 0..1, "sure" | "unsure" | "unknown")"""
    total = {}
    for source, rule, strength, _ in evidence:
        for kind, p in points(rule).items():
            total[kind] = total.get(kind, 0) + round(p * strength * TRUST.get(source, 1.0), 2)
    ranked = sorted(((round(v, 2), k) for k, v in total.items() if v > 0), reverse=True)
    if not ranked:
        return "", 0.0, "unknown"
    top, kind = ranked[0]
    second = ranked[1][0] if len(ranked) > 1 else 0
    # The lead over the runner-up, scaled down while the winner has few points in total.
    sure = round((top - second) / top * min(1.0, top / 6.0), 2)
    return kind, sure, "sure" if top >= ENOUGH and sure >= LEAD else "unsure" if top >= SOME else "unknown"


def explain(evidence):
    """What an administrator sees: the leading types with their points, the sources behind the winner, and what each
    source on its own points to (to say where they disagree)."""
    total, by = {}, {}
    for source, rule, strength, _ in evidence:
        for kind, p in points(rule).items():
            v = round(p * strength * TRUST.get(source, 1.0), 2)
            total[kind] = total.get(kind, 0) + v
            by.setdefault(source, {})[kind] = by.get(source, {}).get(kind, 0) + v
    ranked = sorted(((round(v, 1), k) for k, v in total.items() if v > 0), reverse=True)[:3]
    top = ranked[0][1] if ranked else ""
    says = {src: max(t.items(), key=lambda kv: kv[1])[0] for src, t in by.items() if t and max(t.values()) > 0}
    return {"points": [[k, v] for v, k in ranked], "from": sorted(src for src, t in by.items() if t.get(top, 0) > 0), "says": says}


def mail_facts(domains, now):
    """Per domain, from every mailbox cache: the last mail, the mail of the last 90 days, how its mail is sorted now,
    and what would move if it were each of its likely types (or none)."""
    types, own = ms.load_types(), own_domains()
    what_if = {}
    for d, x in domains.items():
        likely = [k for k, _ in x.get("points", [])[:2]] + [x.get("type") or "", ""]
        what_if[d] = list(dict.fromkeys(likely))
    facts = {d: {"last": 0, "recent": 0, "cats": {}, "moves": {}} for d in domains}
    for path in glob.glob(os.path.join(ms.CACHE, "*.sqlite")):
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
        try:
            content = [f for (f,) in db.execute("SELECT DISTINCT folder FROM msgs") if ms.kind_of(f) in ms.CONTENT]
            for _, _, addr, _, cat, alts, received in ms.sort_mail(db, content, types, what_if):
                host = addr.rpartition("@")[2].lower()
                d = sl.registrable(host)
                if d not in facts or any(host == o or host.endswith("." + o) for o in own):
                    continue
                f = facts[d]
                f["last"] = max(f["last"], received or 0)
                f["recent"] += (received or 0) >= now - 90 * DAY
                f["cats"][cat] = f["cats"].get(cat, 0) + 1
                for t, alt in alts.items():
                    if alt != cat:
                        m = f["moves"].setdefault(t, {})
                        m[cat + ">" + alt] = m.get(cat + ">" + alt, 0) + 1
        except sqlite3.OperationalError as e:
            ms.log(f"a mailbox cache was skipped: {e}")
        finally:
            db.close()
    for d, f in facts.items():
        f["moves"] = {t: sorted(([*k.split(">"), n] for k, n in m.items()), key=lambda r: -r[2]) for t, m in f["moves"].items()}
        domains[d].update(f)


def checked(found):
    """The lookup reads other people's pages, so only what is expected of it is taken over."""
    text = lambda v, n: re.sub(r"[\x00-\x1f\x7f]+", " ", str(v or ""))[:n].strip()
    evidence = [[source, rule, round(min(1.4, max(0.0, float(strength))), 2), [text(w, 60) for w in words[:4]]]
                for source, rule, strength, words in found["evidence"][:60] if source in TRUST and points(rule)]
    return {"evidence": evidence, "name": text(found["name"], 100), "error": text(found["error"], 200)}


def own_domains():
    with open(ms.DIRECTORY) as f:
        d = json.load(f)
    return {x["domain"].lower() for x in d.get("domains", [])} | {(d.get("hostname") or "").lower()} - {""}


def senders():
    """{domain: [messages, mailboxes]} of the mail in every mailbox, outside Junk, Trash and what users sent."""
    own, out = own_domains(), {}
    for path in glob.glob(os.path.join(ms.CACHE, "*.sqlite")):
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=60)
        try:
            folders = [f for (f,) in db.execute("SELECT DISTINCT folder FROM msgs") if ms.kind_of(f) in ms.CONTENT]
            here = {}
            for host, n in db.execute(f"SELECT substr(addr, instr(addr, '@') + 1), COUNT(*) FROM msgs WHERE instr(addr, '@') > 0 "
                                      f"AND folder IN ({','.join('?' * len(folders))}) GROUP BY 1", folders):
                d = sl.registrable(host)
                if d and not any(host.lower() == o or host.lower().endswith("." + o) for o in own):
                    here[d] = here.get(d, 0) + n
        except sqlite3.OperationalError as e:
            ms.log(f"a mailbox cache was skipped: {e}")
            continue
        finally:
            db.close()
        for d, n in here.items():
            x = out.setdefault(d, [0, 0])
            x[0] += n
            x[1] += 1
    return {d: x for d, x in out.items() if x[1] >= MIN_MAILBOXES}


def look_up(domains):
    """Runs sender_lookup.py as nobody: it handles untrusted pages and needs nothing from this server."""
    out = subprocess.run([sys.executable, "-I", "-B", os.path.abspath(sl.__file__)], input=json.dumps(domains).encode(), stdout=subprocess.PIPE,
                         cwd="/", env={}, timeout=5400, check=True, **({"user": NOBODY, "group": NOBODY, "extra_groups": []} if os.getuid() == 0 else {}))
    return json.loads(out.stdout)


def save(domains):
    sf.write_json(ms.SENDERS_FILE, {"updated": int(time.time()), "types": TYPES, "domains": domains}, ms.APP_UID, ms.APP_UID,
                  ensure_ascii=False, separators=(",", ":"))


def main(lookups=True):
    """lookups=False works out the answers and the mail facts again from what was found before (after an update)."""
    now = int(time.time())
    old, seen = ms.read_json(ms.SENDERS_FILE).get("domains", {}), senders()
    if not seen:
        ms.log("no mailbox overview yet; trying again tomorrow")
        return
    # A domain nobody has mail from any more is kept until its next check is due, then dropped.
    domains = {d: x for d, x in old.items() if d in seen or x.get("next", 0) > now}
    for d, x in domains.items():
        x["messages"], x["mailboxes"] = seen.get(d, (0, 0))
    for d, (n, boxes) in seen.items():
        domains.setdefault(d, {"evidence": [], "name": "", "error": "", "checked": 0, "next": 0, "messages": n, "mailboxes": boxes})
    due = sorted((d for d in domains if domains[d]["next"] <= now and d not in sl.KNOWN),
                 key=lambda d: (domains[d]["checked"] > 0, -domains[d]["messages"]))[:PER_NIGHT]
    found = look_up(due) if due and lookups else {}
    for d in due:
        if d not in found:
            continue
        x, new = domains[d], checked(found[d])
        if new["error"] or found[d].get("again"):
            # Not reachable this time: what was found earlier still holds.
            had = {e[0] for e in new["evidence"]}
            new["evidence"] += [e for e in x["evidence"] if e[0] not in had and e[0] in TRUST]
            new["name"] = new["name"] or x["name"]
        new["evidence"] += [e for e in x["evidence"] if e[0] == "earlier"]
        x.update(new, checked=now)
    for d, x in domains.items():
        fixed = [list(e) for e in sl.by_name(d)]
        x["evidence"] = fixed + [e for e in x["evidence"] if e[0] not in ("lists", "domain")]
        x["type"], x["sure"], x["status"] = judge(x["evidence"])
        x.update(explain(x["evidence"]))
        if d in found:
            x["next"] = now + DAY * (1 if found[d].get("again") else AGAIN["failed" if x["error"] and x["status"] != "sure" else x["status"]])
    mail_facts(domains, now)
    save(domains)
    sure = [x for x in domains.values() if x["status"] == "sure"]
    ms.log(f"{len(found)} looked up; {len(sure)} of {len(domains)} domains known, "
           f"{100 * sum(x['messages'] for x in sure) // max(1, sum(x['messages'] for x in domains.values()))}% of their mail")


if __name__ == "__main__":
    main(lookups="--no-lookups" not in sys.argv)
