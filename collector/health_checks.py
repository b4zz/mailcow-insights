#!/usr/bin/env python3
"""Server health, DNS and account-hygiene metrics for mailcow, every 5 minutes.

Sent to VictoriaMetrics, used by Grafana and Insights:

  mailcow_postfix_queue_messages{queue}                     mail waiting in postfix
  mailcow_tls_cert_expiry_timestamp_seconds{host}          mailcow's certificate
  mailcow_container_running / _restarts / _started_timestamp_seconds{container,stack} (mailcow and mailcow-insights)
  mailcow_dnsbl_listed{ip,list}                             1 listed, 0 clean, -1 lookup failed
  mailcow_ptr_ok{ip,ptr}                                    reverse DNS matches the hostname
  mailcow_spf_ip_authorized{domain,ip}                      1 if the domain's SPF allows this server address
  mailcow_hostname_spf{host,status,detail}                  SPF for the server name, used by bounces (MAILER-DAEMON)
  mailcow_dns_check{domain,check,status,detail}             2 ok or info, 1 warning, 0 problem
  mailcow_mailbox_tfa{mailbox,domain}                       two-factor login for the mailcow UI
  mailcow_mailbox_app_passwords{mailbox,domain}
  mailcow_mailbox_last_login_timestamp_seconds{mailbox,domain}
  mailcow_alias_external_forward{address,domain,target}     aliases that forward outside this server

What the domains' DNS records say, and the DKIM keys they should hold, go to state/mailcow/dns.json: Insights shows
from it what to change.

DNS and blocklist lookups run once an hour (cached in the state file) and go through
mailcow's own unbound resolver, because public resolvers are refused by Spamhaus.
Once a day it also looks for a newer mailcow and a newer Insights (versions.py).
Everything here only reads from mailcow.
"""
import calendar
import ipaddress
import json
import os
import re
import subprocess
import time
import traceback

import safe_files as sf
import stores
import versions

MAILCOW = "/opt/mailcow-dockerized"
PREFIX = "mailcowdockerized"
STATE_FILE = "/opt/mailcow-insights/data/collector/health-state.json"
DNS_FILE = "/opt/mailcow-insights/state/mailcow/dns.json"
SETTINGS = "/opt/mailcow-insights/.env"
APP_UID = 101
DNS_EVERY = 3600
DNSBLS = ["zen.spamhaus.org", "bl.spamcop.net", "b.barracudacentral.org", "psbl.surriel.com",
          "bl.mailspike.net", "dnsbl-1.uceprotect.net"]
IPV6_DNSBLS = {"zen.spamhaus.org"}


def conf():
    out = {}
    for line in open(f"{MAILCOW}/mailcow.conf"):
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


CONF = conf()
HOSTNAME = CONF["MAILCOW_HOSTNAME"].lower().rstrip(".")


def run(args, input_=None, env=None, timeout=60):
    return subprocess.run(args, input=input_, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **(env or {})}).stdout


def mysql(sql):
    out = run(["docker", "exec", "-i", "-e", "MYSQL_PWD", f"{PREFIX}-mysql-mailcow-1",
               "mariadb", f"-u{CONF['DBUSER']}", CONF["DBNAME"], "-N", "-B"],
              sql, {"MYSQL_PWD": CONF["DBPASS"]})
    return [line.split("\t") for line in out.split("\n") if line]     # not splitlines(), see mail_stats.mysql


def redis(*args):
    return run(["docker", "exec", "-i", "-e", "REDISCLI_AUTH", f"{PREFIX}-redis-mailcow-1", "redis-cli", "--raw", *args],
               env={"REDISCLI_AUTH": CONF["REDISPASS"]})


def dig(name, rtype):
    """Answers via mailcow's unbound; [] for none, None if the lookup failed.

    A SERVFAIL (for example when a zone's nameservers are briefly unreachable) is a failed lookup,
    not an empty answer; +short would hide the difference, so read the status line too."""
    try:
        # @127.0.0.1 is unbound itself; the container's default resolver is Docker's, which goes via the host.
        out = run(["docker", "exec", f"{PREFIX}-unbound-mailcow-1", "dig", "@127.0.0.1", "+noall", "+comments", "+answer",
                   "+time=3", "+tries=2", rtype, name], timeout=20)
    except subprocess.TimeoutExpired:
        return None
    status = re.search(r"status: ([A-Z]+)", out)
    if not status or status.group(1) not in ("NOERROR", "NXDOMAIN"):
        return None
    answers = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if not line.startswith(";") and len(parts) == 5 and parts[3].upper() == rtype.upper():
            answers.append(parts[4].strip())
    return answers


def txt(name):
    answers = dig(name, "TXT")
    if answers is None:
        return None
    # dig prints long TXT records as several quoted chunks.
    return ["".join(re.findall(r'"((?:[^"\\]|\\.)*)"', a)) or a for a in answers]


# ---------------------------------------------------------------- checks

def queue():
    counts = {q: 0 for q in ("active", "deferred", "hold", "incoming", "maildrop")}
    for line in run(["docker", "exec", f"{PREFIX}-postfix-mailcow-1", "postqueue", "-j"]).splitlines():
        try:
            name = json.loads(line).get("queue_name", "other")
        except ValueError:
            continue
        counts[name] = counts.get(name, 0) + 1
    return counts


def cert_expiry():
    out = run(["openssl", "x509", "-enddate", "-noout", "-in", f"{MAILCOW}/data/assets/ssl/cert.pem"])
    m = re.search(r"notAfter=(.+)", out)
    if not m:
        return None
    return calendar.timegm(time.strptime(m.group(1).strip(), "%b %d %H:%M:%S %Y %Z"))


STACKS = {PREFIX: "mailcow", "mailcow-insights": "mailcow-insights"}


def containers():
    """(stack, name, running, restarts, started, health) for mailcow's containers and this project's own."""
    out = []
    for project, stack in STACKS.items():
        names = run(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Names}}"]).split()
        if not names:
            continue
        for raw in json.loads(run(["docker", "inspect", *names]) or "[]"):
            name = re.sub(rf"^/?{PREFIX}-(.+)-mailcow-\d+$", r"\1", raw["Name"]).lstrip("/")
            st = raw["State"]
            started = st.get("StartedAt", "")[:19]
            started_ts = calendar.timegm(time.strptime(started, "%Y-%m-%dT%H:%M:%S")) if started[:4] > "0001" else 0
            health = (st.get("Health") or {}).get("Status", "")
            out.append((stack, name, 1 if st.get("Running") else 0, raw.get("RestartCount", 0), started_ts, health))
    return out


def server_ips():
    ips = []
    for rtype in ("A", "AAAA"):
        for a in dig(HOSTNAME, rtype) or []:
            try:
                ips.append(ipaddress.ip_address(a))
            except ValueError:
                pass
    return ips


def host_ips():
    """Public addresses outgoing mail may leave from: the SNAT addresses mailcow pins (SNAT_TO_SOURCE,
    SNAT6_TO_SOURCE), otherwise every public address configured on the host for that IP version."""
    pinned = {}
    for key, version in (("SNAT_TO_SOURCE", 4), ("SNAT6_TO_SOURCE", 6)):
        try:
            pinned[version] = ipaddress.ip_address(CONF.get(key, "").strip())
        except ValueError:
            pass
    found = set(pinned.values())
    for line in run(["ip", "-o", "addr", "show", "scope", "global"]).splitlines():
        m = re.search(r"inet6? ([0-9a-f.:]+)/", line)
        if m:
            try:
                ip = ipaddress.ip_address(m.group(1))
            except ValueError:
                continue
            if ip.is_global and ip.version not in pinned:
                found.add(ip)
    return found


def spf_networks(domain, depth=0, seen=None):
    """Networks an SPF record allows, following include, redirect, a and mx (up to 10 lookups)."""
    seen = seen if seen is not None else set()
    if depth > 4 or domain in seen or len(seen) > 10:
        return []
    seen.add(domain)
    records = [r for r in txt(domain) or [] if r.lower().startswith("v=spf1")]
    if len(records) != 1:
        return []
    nets = []
    for term in records[0].split()[1:]:
        t = term.lstrip("+").lower()
        if t.startswith(("-", "~", "?")):
            continue
        key, _, val = t.partition(":")
        if "=" in key:
            key, val = key.split("=", 1)
        if key in ("ip4", "ip6"):
            try:
                nets.append(ipaddress.ip_network(val, strict=False))
            except ValueError:
                pass
        elif key in ("a", "mx"):
            name, _, cidr = (val or domain).partition("/")
            hosts = [name] if key == "a" else [a.split()[-1].rstrip(".") for a in dig(name, "MX") or [] if a.split()]
            for h in hosts:
                for rtype in ("A", "AAAA"):
                    for a in dig(h, rtype) or []:
                        try:
                            nets.append(ipaddress.ip_network(a))
                        except ValueError:
                            pass
        elif key in ("include", "redirect") and val:
            nets += spf_networks(val, depth + 1, seen)
    return nets


def spf_authorization(domains, ips):
    rows = []
    for d in domains:
        nets = spf_networks(d)
        for ip in ips:
            rows.append((d, str(ip), 1 if any(ip.version == n.version and ip in n for n in nets) else 0))
    return rows


def hostname_spf(ips):
    """Bounces are sent as MAILER-DAEMON@<hostname> with an empty envelope sender, so receivers check SPF
    for the hostname itself. Without it, they fail DMARC under the parent domain's policy."""
    records = [r for r in txt(HOSTNAME) or [] if r.lower().startswith("v=spf1")]
    if not records:
        return (HOSTNAME, "problem", f'no SPF record; add TXT {HOSTNAME} "v=spf1 a -all"')
    nets = spf_networks(HOSTNAME)
    missing = [str(ip) for ip in ips if not any(ip.version == n.version and ip in n for n in nets)]
    if missing:
        return (HOSTNAME, "warning", "SPF does not allow " + ", ".join(missing))
    return (HOSTNAME, "ok", records[0][:80])


def dnsbl(ips):
    out = []
    for ip in ips:
        rev = ip.reverse_pointer.rsplit(".", 2)[0]
        for bl in DNSBLS:
            if ip.version == 6 and bl not in IPV6_DNSBLS:
                continue
            answers = dig(f"{rev}.{bl}", "A")
            if answers is None or any(a.startswith("127.255.255.") for a in answers):
                listed = -1  # resolver refused or rate limited
            else:
                listed = 1 if any(a.startswith("127.") for a in answers) else 0
            out.append((str(ip), bl, listed))
    return out


def ptr(ips, previous=()):
    """(ip, first PTR name, matches hostname). A lookup that keeps failing keeps the last known result."""
    known = {ip: (name, ok) for ip, name, ok in previous}
    out = []
    for ip in ips:
        answers = dig(ip.reverse_pointer, "PTR")
        if answers is None:
            time.sleep(5)
            answers = dig(ip.reverse_pointer, "PTR")
        if answers is None and str(ip) in known:
            out.append((str(ip), *known[str(ip)]))
            continue
        names = [n.rstrip(".").lower() for n in answers or []]
        out.append((str(ip), names[0] if names else "", 1 if HOSTNAME in names else 0))
    return out


def domain_checks(domains, ips):
    """(domain, check, status, detail) for every domain, and what was found: {domain: {"mx", "spf", "dkim", "dmarc"}};
    None there means that the lookup failed."""
    selectors = dict(zip(*[iter(redis("HGETALL", "DKIM_SELECTORS").split())] * 2))
    pubkeys = dict(zip(*[iter(redis("HGETALL", "DKIM_PUB_KEYS").split())] * 2))
    v4 = [str(i) for i in ips if i.version == 4]
    # Domains without mailboxes never send, so a missing DKIM key there is expected.
    sending = {d.lower() for (d,) in mysql("SELECT DISTINCT domain FROM mailbox WHERE active = 1")}
    rows, facts = [], {}

    def add(domain, check, status, detail):
        rows.append((domain, check, status, detail[:120]))

    for d in domains:
        mx = dig(d, "MX")
        mx_hosts = [a.split()[-1].rstrip(".").lower() for a in mx or [] if a.split()]
        if mx is None:
            add(d, "MX", "warning", "lookup failed")
        elif HOSTNAME in mx_hosts:
            add(d, "MX", "ok", f"points to {HOSTNAME}")
        elif mx_hosts:
            add(d, "MX", "problem", "points elsewhere: " + ", ".join(mx_hosts[:3]))
        else:
            add(d, "MX", "problem", "no MX record")

        found = facts[d] = {"mx": None if mx is None else mx_hosts}
        spf_txt = txt(d)
        records = [r for r in spf_txt or [] if r.lower().startswith("v=spf1")]
        found["spf"] = None if spf_txt is None else records
        if spf_txt is None:
            add(d, "SPF", "warning", "lookup failed")
        elif not records:
            add(d, "SPF", "problem", "no SPF record")
        elif len(records) > 1:
            add(d, "SPF", "problem", "more than one SPF record")
        else:
            spf = records[0]
            low = spf.lower()
            authorized = (re.search(r"(^|\s)[+]?mx(\s|$)", low) and HOSTNAME in mx_hosts) or any(f"ip4:{ip}" in low for ip in v4) \
                or f"a:{HOSTNAME}" in low or "include:" in low
            if "+all" in low or re.search(r"(^|\s)all(\s|$)", low):
                add(d, "SPF", "problem", "allows every server (+all)")
            elif not authorized:
                add(d, "SPF", "problem", "does not list this server")
            elif "-all" in low:
                add(d, "SPF", "ok", "strict (-all)")
            else:
                add(d, "SPF", "warning", "soft (" + (re.search(r"[~?]all", low).group(0) if re.search(r"[~?]all", low) else "no all") + ")")

        sel = selectors.get(d)
        found["dkim"] = {}
        if (not sel or d not in pubkeys) and d.lower() not in sending:
            add(d, "DKIM", "info", "not needed: no mailboxes send from this domain")
        elif not sel or d not in pubkeys:
            add(d, "DKIM", "warning", f"no DKIM key on {HOSTNAME}")
        else:
            recs = txt(f"{sel}._domainkey.{d}")
            joined = " ".join(recs or []).replace(" ", "")
            m = re.search(r"p=([A-Za-z0-9+/=]+)", joined)
            found["dkim"] = {"selector": sel, "key": pubkeys[d], "found": None if recs is None else bool(m)}
            if recs is None:
                add(d, "DKIM", "warning", "lookup failed")
            elif not m:
                add(d, "DKIM", "problem", f"no record at {sel}._domainkey")
            elif m.group(1) == pubkeys[d]:
                add(d, "DKIM", "ok", f"selector {sel} matches")
            else:
                add(d, "DKIM", "problem", f"selector {sel} does not match the key on {HOSTNAME}")

        dmarc_txt = txt(f"_dmarc.{d}")
        recs = [r for r in dmarc_txt or [] if r.lower().startswith("v=dmarc1")]
        found["dmarc"] = None if dmarc_txt is None else recs
        if dmarc_txt is None:
            add(d, "DMARC", "warning", "lookup failed")
        elif not recs:
            add(d, "DMARC", "problem", "no DMARC record")
        else:
            p = re.search(r"\bp=(\w+)", recs[0].lower())
            policy = p.group(1) if p else "none"
            rua = "reports on" if "rua=" in recs[0].lower() else "no reports"
            add(d, "DMARC", "ok" if policy in ("reject", "quarantine") else "warning", f"p={policy}, {rua}")

        sts = [r for r in txt(f"_mta-sts.{d}") or [] if r.lower().startswith("v=stsv1")]
        add(d, "MTA-STS", "ok" if sts else "info", "published" if sts else "not published (optional)")
    return rows, facts


def write_facts(facts):
    """For the app: what the DNS records say, readable by it and nobody else."""
    reports = ""
    if os.path.exists(SETTINGS):
        reports = next((l.split("=", 1)[1].strip().strip("\"'").lower() for l in open(SETTINGS) if l.startswith("DMARC_MAILBOX=")), "")
    sf.folder(os.path.dirname(DNS_FILE), 0, APP_UID, 0o750)
    sf.write_json(DNS_FILE, {"host": HOSTNAME, "reports": reports, "domains": {d.lower(): x for d, x in facts.items()}}, 0, APP_UID, 0o640)


def hygiene():
    rows = {}
    for username, domain in mysql("SELECT username, domain FROM mailbox WHERE active = 1"):
        rows[username.lower()] = {"domain": domain, "tfa": 0, "apps": 0, "last": 0}
    for (username,) in mysql("SELECT DISTINCT username FROM tfa WHERE active = 1"):
        if username.lower() in rows:
            rows[username.lower()]["tfa"] = 1
    for username, n in mysql("SELECT mailbox, COUNT(*) FROM app_passwd WHERE active = 1 GROUP BY mailbox"):
        if username.lower() in rows:
            rows[username.lower()]["apps"] = int(n)
    for username, ts in mysql("SELECT username, UNIX_TIMESTAMP(MAX(datetime)) FROM sasl_log GROUP BY username"):
        if username.lower() in rows and ts not in ("", "NULL"):
            rows[username.lower()]["last"] = int(float(ts))
    local = {d.lower() for (d,) in mysql("SELECT domain FROM domain UNION SELECT alias_domain FROM alias_domain")}
    forwards = []
    for address, goto, domain in mysql("SELECT address, goto, domain FROM alias WHERE active = 1"):
        for target in goto.split(","):
            target = target.strip().lower()
            tdom = target.split("@", 1)[1] if "@" in target else ""
            if tdom and tdom not in local:
                forwards.append((address.lower(), domain.lower(), target))
    return rows, forwards


# ---------------------------------------------------------------- output

def label(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def main():
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
    now = int(time.time())
    lines = []

    def add(name, labels, value):
        rendered = ",".join(f'{k}="{label(v)}"' for k, v in labels.items())
        lines.append(f"{name}{{{rendered}}} {value} {now * 1000}")

    for q, n in queue().items():
        add("mailcow_postfix_queue_messages", {"queue": q}, n)
    exp = cert_expiry()
    if exp:
        add("mailcow_tls_cert_expiry_timestamp_seconds", {"host": HOSTNAME}, exp)
    for stack, name, running, restarts, started, health in containers():
        add("mailcow_container_running", {"container": name, "stack": stack, "health": health or "none"}, running)
        add("mailcow_container_restarts", {"container": name, "stack": stack}, restarts)
        add("mailcow_container_started_timestamp_seconds", {"container": name, "stack": stack}, started)

    if now - state.get("dns_at", 0) > DNS_EVERY or not os.path.exists(DNS_FILE):
        ips = server_ips()
        domains = [d for (d,) in mysql("SELECT domain FROM domain WHERE active = 1 ORDER BY domain")]
        own = sorted(set(ips) | host_ips(), key=str)
        checks, facts = domain_checks(domains, ips)
        write_facts(facts)
        state.update(dns_at=now, dnsbl=dnsbl(ips), ptr=ptr(ips, state.get("ptr", [])), domains=checks,
                     spf_ips=spf_authorization(domains, own), hostname_spf=hostname_spf(own))
        with open(STATE_FILE + ".tmp", "w") as f:
            json.dump(state, f)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)
    for ip, bl, listed in state.get("dnsbl", []):
        add("mailcow_dnsbl_listed", {"ip": ip, "list": bl}, listed)
    for ip, name, ok in state.get("ptr", []):
        add("mailcow_ptr_ok", {"ip": ip, "ptr": name or "none"}, ok)
    for domain, ip, ok in state.get("spf_ips", []):
        add("mailcow_spf_ip_authorized", {"domain": domain, "ip": ip}, ok)
    if state.get("hostname_spf"):
        host, status, detail = state["hostname_spf"]
        add("mailcow_hostname_spf", {"host": host, "status": status, "detail": detail}, {"ok": 2, "warning": 1, "problem": 0}[status])
    score = {"ok": 2, "info": 2, "warning": 1, "problem": 0}
    for domain, check, status, detail in state.get("domains", []):
        add("mailcow_dns_check", {"domain": domain, "check": check, "status": status, "detail": detail}, score[status])

    boxes, forwards = hygiene()
    for box, r in boxes.items():
        labels = {"mailbox": box, "domain": r["domain"]}
        add("mailcow_mailbox_tfa", labels, r["tfa"])
        add("mailcow_mailbox_app_passwords", labels, r["apps"])
        if r["last"]:
            add("mailcow_mailbox_last_login_timestamp_seconds", labels, r["last"])
    for address, domain, target in forwards:
        add("mailcow_alias_external_forward", {"address": address, "domain": domain, "target": target}, 1)

    stores.ask(f"{stores.VM}/api/v1/import/prometheus", "\n".join(lines).encode(), timeout=30).read()
    print(f"health: {len(lines)} samples", flush=True)
    try:  # last, so that a slow answer from outside never delays the measurements
        versions.check(now)
    except Exception:
        traceback.print_exc()


if __name__ == "__main__":
    main()
