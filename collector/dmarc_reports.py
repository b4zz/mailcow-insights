#!/usr/bin/env python3
"""Reads DMARC aggregate reports from the postmaster mailbox and writes them to VictoriaLogs as service:dmarc.

Anyone on the internet can email these addresses, so attachments are treated as hostile:
sizes are capped, XML with a DTD is refused, only reports about domains hosted here are kept, and a report that cannot be
read is skipped, whatever is wrong with it.
Mail is only read, never changed.
"""
import email
import gzip
import io
import json
import os
import re
import subprocess
import time
import urllib.parse
# extract_xml() refuses DTDs, which the attacks with XML need.
# nosemgrep: python.lang.security.use-defused-xml.use-defused-xml
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone

from mail_stats import MAILCOW_CONF, STATE_DIR, AsnLookup, mysql, public_ip
from stores import VL, ask

# The mailbox the domains' DMARC rua= addresses deliver to (DMARC_MAILBOX in .env); empty turns the import off.
MAILBOX = os.environ.get("DMARC_MAILBOX", "").strip().lower()
DOVECOT_CONTAINER = "mailcowdockerized-dovecot-mailcow-1"
STATE_FILE = f"{STATE_DIR}/dmarc-state.json"


def own_ips():
    """This server's sending addresses: MAILCOW_HOSTNAME's A/AAAA records, every public address on the host,
    and any extra ones listed in DMARC_OWN_IPS (space or comma separated, e.g. an old address still in reports)."""
    import ipaddress
    import socket
    found = set(re.split(r"[\s,]+", os.environ.get("DMARC_OWN_IPS", "").strip())) - {""}
    try:
        host = next((l.split("=", 1)[1].strip() for l in open(MAILCOW_CONF) if l.startswith("MAILCOW_HOSTNAME=")), "")
        found |= {a[4][0] for a in socket.getaddrinfo(host, None)} if host else set()
    except OSError:
        pass
    out = subprocess.run(["ip", "-o", "addr", "show", "scope", "global"], capture_output=True, text=True).stdout
    for addr in re.findall(r"inet6? ([0-9a-f.:]+)/", out):
        if ipaddress.ip_address(addr).is_global:
            found.add(addr)
    return found


OWN_IPS = set()
MAX_XML_BYTES = 20 * 1024 * 1024
# As long as VictoriaLogs keeps rows, less a margin; older ones would be dropped on arrival.
MAX_AGE_DAYS = int(os.environ.get("KEEP_DAYS") or 400) - 5
BATCH = 200


def doveadm(*args):
    return subprocess.run(["docker", "exec", DOVECOT_CONTAINER, "doveadm", *args],
                          capture_output=True, timeout=120).stdout


def extract_xml(part):
    name = (part.get_filename() or "").lower()
    kind = part.get_content_type()
    data = part.get_payload(decode=True) or b""
    if name.endswith((".gz", ".gzip")) or "gzip" in kind:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            xml = f.read(MAX_XML_BYTES + 1)
    elif name.endswith(".zip") or "zip" in kind:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            info = next(iter(z.infolist()), None)
            if not info:
                return None
            with z.open(info) as f:     # what the file says about its size may be a lie
                xml = f.read(MAX_XML_BYTES + 1)
    elif name.endswith(".xml") or kind.endswith("xml"):
        xml = data
    else:
        return None
    plain = xml.replace(b"\0", b"")      # the same check for UTF-16, which has a zero in every letter
    if len(xml) > MAX_XML_BYTES or b"<!DOCTYPE" in plain or b"<!ENTITY" in plain:
        return None
    return xml


def text(node, path):
    found = node.find(path) if node is not None else None
    return (found.text or "").strip()[:255] if found is not None else ""


def parse_report(xml, domains):
    root = ET.fromstring(xml)  # nosec B314
    for el in root.iter():
        el.tag = el.tag.rsplit("}", 1)[-1]
    if root.tag != "feedback":
        return None, []
    org = text(root, "report_metadata/org_name")
    report_id = text(root, "report_metadata/report_id")
    domain = text(root, "policy_published/domain").lower()
    if domain not in domains or not report_id:
        return None, []
    begin = int(text(root, "report_metadata/date_range/begin"))
    if not 0 < begin <= time.time() or time.time() - begin > MAX_AGE_DAYS * 86400:
        return f"{org}|{report_id}", []
    rows = []
    for rec in root.findall("record"):
        dkim, spf = text(rec, "row/policy_evaluated/dkim"), text(rec, "row/policy_evaluated/spf")
        rows.append({
            "begin": begin, "reporter": org, "report_id": report_id, "domain": domain,
            "policy": text(root, "policy_published/p"),
            "source_ip": text(rec, "row/source_ip"), "n": int(text(rec, "row/count") or 0),
            "disposition": text(rec, "row/policy_evaluated/disposition"),
            "dkim": dkim, "spf": spf, "result": "pass" if "pass" in (dkim, spf) else "fail",
            "header_from": text(rec, "identifiers/header_from").lower(),
            "dkim_domain": text(rec, "auth_results/dkim/domain").lower(),
            "spf_domain": text(rec, "auth_results/spf/domain").lower(),
        })
    return f"{org}|{report_id}", rows


def reports_in(raw, domains):
    """([(key, rows)], [what went wrong]) for one email. It comes from anybody, so nothing in it may stop the import: that
    would happen again at every run, as the email stays where it is."""
    out, bad = [], []
    try:
        parts = [p for p in email.message_from_bytes(raw).walk() if not p.is_multipart()]
    except Exception as e:
        return out, [type(e).__name__]
    for part in parts:
        try:
            xml = extract_xml(part)
            key, rows = parse_report(xml, domains) if xml else (None, [])
        except Exception as e:
            bad.append(type(e).__name__)
            continue
        if key:
            out.append((key, rows))
    return out, bad


def write_rows(rows, lookup):
    lookup.prepare({ip for ip in (public_ip(r["source_ip"]) for r in rows) if ip})
    lines = []
    for r in rows:
        country, asn, as_name = lookup.get(r["source_ip"])
        lines.append(json.dumps({
            "_time": datetime.fromtimestamp(r.pop("begin"), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "_msg": f"dmarc {r['result']} {r['header_from']} from {r['source_ip']} n={r['n']} reported by {r['reporter']}",
            "service": "dmarc", "own_server": "yes" if r["source_ip"] in OWN_IPS else "no",
            "country": country or "unknown", "asn": asn, "as_name": as_name, **r,
        }))
    if lines:
        params = urllib.parse.urlencode({"_stream_fields": "service", "_time_field": "_time", "_msg_field": "_msg"})
        ask(f"{VL}/insert/jsonline?{params}", "\n".join(lines).encode(), {"Content-Type": "application/stream+json"}, timeout=120).read()


def save(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def main():
    global OWN_IPS
    if not MAILBOX:
        print("DMARC_MAILBOX is not set in .env; skipping the DMARC report import.")
        return
    OWN_IPS = own_ips()
    state = {"uids": {}, "reports": []}
    if os.path.exists(STATE_FILE):
        state = json.load(open(STATE_FILE))
    seen = set(state["reports"])
    domains = {row[0].lower() for row in mysql("SELECT domain FROM domain")}
    lookup = AsnLookup()

    found = [line.split() for line in doveadm("search", "-u", MAILBOX, "mailbox", "*", "subject", "Report domain").decode().splitlines()]
    pending = sorted((g, int(u)) for g, u in (x for x in found if len(x) == 2) if int(u) > state["uids"].get(g, 0))
    print(f"{len(found)} report mails, {len(pending)} new", flush=True)

    rows, parsed, skipped, duplicates = [], 0, 0, 0
    for i, (guid, uid) in enumerate(pending, 1):
        raw = doveadm("-f", "flow", "fetch", "-u", MAILBOX, "text", "mailbox-guid", guid, "uid", str(uid))
        start = raw.find(b"text=")
        found_here, bad = reports_in(raw[start + 5:] if start >= 0 else b"", domains)
        for error in bad:
            print(f"skipped {guid[:8]}/{uid}: {error}", flush=True)
        skipped += len(bad)
        for key, new in found_here:
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
            parsed += 1
            rows.extend(new)
        state["uids"][guid] = max(state["uids"].get(guid, 0), uid)
        if i % BATCH == 0 or i == len(pending):
            write_rows(rows, lookup)
            rows = []
            state["reports"] = sorted(seen)
            save(state)
            print(f"{i}/{len(pending)} mails, {parsed} reports, {duplicates} duplicates, {skipped} unreadable", flush=True)


if __name__ == "__main__":
    main()
