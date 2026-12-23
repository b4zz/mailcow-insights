#!/usr/bin/env python3
"""Collects what the logs alone cannot provide, every 5 minutes.

- Mailbox and domain usage and quotas from mailcow's database, sent to VictoriaMetrics.
- Logins enriched with country and network, written to VictoriaLogs as service:login.
  Country and ASN come from the DNS zones rspamd uses, so only the looked-up IP leaves the host.
"""
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from stores import VL, VM, ask

MAILCOW_CONF = "/opt/mailcow-dockerized/mailcow.conf"
MYSQL_CONTAINER = "mailcowdockerized-mysql-mailcow-1"
STATE_DIR = "/opt/mailcow-insights/data/collector"
STATE_FILE = f"{STATE_DIR}/state.json"
CACHE_FILE = f"{STATE_DIR}/asn-cache.json"
BUCKET_SECONDS = 300
CHUNK = timedelta(days=1)
# Vector ships within seconds; this margin keeps a window from closing on lines still in flight.
SETTLE = timedelta(seconds=120)
CACHE_TTL = 30 * 86400
CACHE_RETRY = 86400
LOOKUPS_PER_SECOND = 6


def fmt(ts):
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def mysql(sql):
    conf = dict(
        line.strip().split("=", 1)
        for line in open(MAILCOW_CONF)
        if re.match(r"^DB(USER|PASS|NAME)=", line)
    )
    # A bare -e copies the value from this process's environment, keeping it out of `ps`.
    out = subprocess.run(
        ["docker", "exec", "-i", "-e", "MYSQL_PWD", MYSQL_CONTAINER,
         "mariadb", f"-u{conf['DBUSER']}", conf["DBNAME"], "-N", "-B"],
        input=sql, capture_output=True, text=True, check=True, timeout=60,
        env={**os.environ, "MYSQL_PWD": conf["DBPASS"]},
    ).stdout
    # Batch mode escapes tabs and newlines inside values, so rows end at "\n" only. str.splitlines() would also
    # split on characters it leaves alone (U+2028, form feed, \x1c-\x1e, \x85), which spam subjects contain.
    return [line.split("\t") for line in out.split("\n") if line]


def prom_label(value):
    return value.replace("\\", "\\\\").replace('"', '\\"')


def collect_usage():
    """Sends usage metrics and returns the set of real mailbox addresses."""
    now_ms = int(time.time() * 1000)
    lines = []

    def add(name, labels, value):
        rendered = ",".join(f'{k}="{prom_label(v)}"' for k, v in labels.items())
        lines.append(f"{name}{{{rendered}}} {value} {now_ms}")

    mailboxes = set()
    for username, domain, quota, active, used, messages in mysql(
        "SELECT m.username, m.domain, m.quota, m.active, COALESCE(q.bytes, 0), COALESCE(q.messages, 0) "
        "FROM mailbox m LEFT JOIN quota2 q ON q.username = m.username"
    ):
        mailboxes.add(username.lower())
        labels = {"mailbox": username, "domain": domain}
        add("mailcow_mailbox_used_bytes", labels, used)
        add("mailcow_mailbox_messages", labels, messages)
        add("mailcow_mailbox_quota_bytes", labels, quota)
        add("mailcow_mailbox_active", labels, active)

    # domain.quota and domain.maxquota are stored in MiB.
    for domain, quota, maxquota, active in mysql("SELECT domain, quota, maxquota, active FROM domain"):
        labels = {"domain": domain}
        add("mailcow_domain_quota_bytes", labels, int(quota) * 1048576)
        add("mailcow_domain_mailbox_max_quota_bytes", labels, int(maxquota) * 1048576)
        add("mailcow_domain_active", labels, active)

    for domain, count in mysql("SELECT domain, COUNT(*) FROM alias GROUP BY domain"):
        add("mailcow_domain_aliases", {"domain": domain}, count)

    ask(f"{VM}/api/v1/import/prometheus", "\n".join(lines).encode(), timeout=30).read()
    print(f"usage: {len(lines)} samples", flush=True)
    return mailboxes


def vl_query(query):
    data = urllib.parse.urlencode({"query": query}).encode()
    with ask(f"{VL}/select/logsql/query", data, timeout=300) as resp:
        for line in resp:
            if line.strip():
                yield json.loads(line)


class AsnLookup:
    def __init__(self):
        self.cache = {}
        if os.path.exists(CACHE_FILE):
            self.cache = json.load(open(CACHE_FILE))
        self.lock = threading.Lock()
        self.next_slot = 0.0

    def save(self):
        with self.lock:
            snapshot = json.dumps(self.cache)
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write(snapshot)
        os.replace(tmp, CACHE_FILE)

    def _txt(self, name):
        with self.lock:
            now = time.monotonic()
            wait = self.next_slot - now
            self.next_slot = max(now, self.next_slot) + 1 / LOOKUPS_PER_SECOND
        if wait > 0:
            time.sleep(wait)
        try:
            out = subprocess.run(
                ["dig", "+short", "+time=2", "+tries=2", "TXT", name],
                capture_output=True, text=True, timeout=15,
            ).stdout
        except subprocess.TimeoutExpired:
            return ""
        return out.splitlines()[0].strip().strip('"') if out.strip() else ""

    def _fresh(self, entry):
        ttl = CACHE_TTL if entry.get("country") or entry.get("name") else CACHE_RETRY
        return time.time() - entry["at"] < ttl

    def _resolve_ip(self, ip):
        addr = ipaddress.ip_address(ip)
        zone = "asn.rspamd.com" if addr.version == 4 else "asn6.rspamd.com"
        rev = addr.reverse_pointer.rsplit(".", 2)[0]
        fields = self._txt(f"{rev}.{zone}").split("|")
        entry = {"at": time.time()}
        if len(fields) >= 3:
            entry["asn"] = fields[0].split()[0] if fields[0].split() else ""
            entry["country"] = fields[2].strip().upper()
        with self.lock:
            self.cache[ip] = entry

    def _resolve_asn(self, asn):
        fields = self._txt(f"AS{asn}.asn.cymru.com").split("|")
        name = fields[4].strip() if len(fields) >= 5 else ""
        with self.lock:
            self.cache[f"AS{asn}"] = {"at": time.time(), "name": name}

    def prepare(self, ips):
        todo = [ip for ip in ips if ip not in self.cache or not self._fresh(self.cache[ip])]
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(self._resolve_ip, todo))
        asns = {self.cache[ip].get("asn") for ip in ips} - {None, ""}
        todo_asns = [a for a in asns if f"AS{a}" not in self.cache or not self._fresh(self.cache[f"AS{a}"])]
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(self._resolve_asn, todo_asns))
        if todo or todo_asns:
            self.save()
        print(f"lookups: {len(todo)} IPs, {len(todo_asns)} networks", flush=True)

    def get(self, ip):
        entry = self.cache.get(ip, {})
        asn = entry.get("asn", "")
        name = self.cache.get(f"AS{asn}", {}).get("name", "") if asn else ""
        return entry.get("country", ""), asn, name


def public_ip(value):
    try:
        addr = ipaddress.ip_address(value)
    except (TypeError, ValueError):
        return None
    return value if addr.is_global else None


def login_events(start, end):
    """Yields (time, ip, user, source, result, attempts), skipping internal clients such as SOGo."""
    window = f"_time:[{fmt(start)}, {fmt(end)})"

    for row in vl_query(f'{window} service:postfix "authentication failed" | fields _time, client_ip, sasl_username'):
        yield row["_time"], row.get("client_ip"), row.get("sasl_username", ""), "smtp", "failed", 1

    for row in vl_query(f'{window} service:dovecot "auth failed" | fields _time, _msg, client_ip, user'):
        attempts = re.search(r"auth failed, (\d+) attempts", row["_msg"])
        proto = re.search(r"(\w+)-login:", row["_msg"])
        yield (row["_time"], row.get("client_ip"), row.get("user", ""), proto.group(1) if proto else "imap",
               "failed", int(attempts.group(1)) if attempts else 1)

    for row in vl_query(f'{window} service:postfix sasl_method | fields _time, client_ip, sasl_username'):
        yield row["_time"], row.get("client_ip"), row.get("sasl_username", ""), "smtp", "success", 1

    for row in vl_query(f'{window} service:dovecot "-login: Login:" | fields _time, _msg, client_ip, user'):
        proto = re.search(r"(\w+)-login:", row["_msg"])
        yield row["_time"], row.get("client_ip"), row.get("user", ""), proto.group(1) if proto else "imap", "success", 1


def bucket(ts):
    seconds = datetime.fromisoformat(ts.replace("Z", "+00:00")[:19] + "+00:00").timestamp()
    return int(seconds // BUCKET_SECONDS * BUCKET_SECONDS)


def process_window(start, end, lookup, mailboxes):
    counts = Counter()
    for ts, ip, user, source, result, attempts in login_events(start, end):
        ip = public_ip(ip)
        if ip:
            counts[(bucket(ts), ip, user, source, result)] += attempts

    lookup.prepare({key[1] for key in counts})

    rows = []
    for (ts, ip, user, source, result), n in counts.items():
        country, asn, as_name = lookup.get(ip)
        rows.append(json.dumps({
            "_time": datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "_msg": f"{result} {source} login user={user} ip={ip} country={country} asn={asn} n={n}",
            "service": "login",
            "result": result,
            "source": source,
            "client_ip": ip,
            "user": user,
            "known_user": "yes" if user.lower() in mailboxes else "no",
            "country": country or "unknown",
            "asn": asn,
            "as_name": as_name,
            "n": n,
        }))
    if rows:
        params = urllib.parse.urlencode({"_stream_fields": "service", "_time_field": "_time", "_msg_field": "_msg"})
        # VictoriaLogs answers 200 but drops the rows if this is left as urllib's default form type.
        ask(f"{VL}/insert/jsonline?{params}", "\n".join(rows).encode(), {"Content-Type": "application/stream+json"}, timeout=120).read()
    print(f"logins {fmt(start)} to {fmt(end)}: {len(rows)} records", flush=True)


def main():
    os.makedirs(STATE_DIR, exist_ok=True)
    mailboxes = collect_usage()

    if os.path.exists(STATE_FILE):
        start = datetime.fromisoformat(json.load(open(STATE_FILE))["logins_until"])
    elif len(sys.argv) > 1:
        start = datetime.fromisoformat(sys.argv[1])
    else:
        start = datetime.now(timezone.utc) - timedelta(minutes=10)

    # Whole buckets only, so a later window never writes a second record for the same key.
    limit = datetime.now(timezone.utc) - SETTLE
    limit = datetime.fromtimestamp(limit.timestamp() // BUCKET_SECONDS * BUCKET_SECONDS, timezone.utc)
    lookup = AsnLookup()
    while start < limit:
        end = min(start + CHUNK, limit)
        process_window(start, end, lookup, mailboxes)
        with open(STATE_FILE, "w") as f:
            json.dump({"logins_until": end.isoformat()}, f)
        start = end


if __name__ == "__main__":
    main()
