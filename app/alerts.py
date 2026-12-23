"""Insights alerts: signs of disruption, attack, account compromise or domain hijack, for immediate emails.

detect() looks at the last minutes of logs (VictoriaLogs) and metrics (VictoriaMetrics) and returns the alerts that
apply right now. Each alert has a stable key, so the notifier emails it once (and says when a lasting problem is over).
Thresholds compare with the server's own recent history where that is meaningful, so a mailbox that is always under
attack does not alert every hour, while one that suddenly sends spam does.

  disruption  mail queue growing, a mailcow container stopped                         (administrators)
  attack      sign-in failures far above normal, server-wide, per domain or on one mailbox
  compromise  password guessed after failures from a new address, sign-in from a country new for the account,
              outgoing spam or a sending burst from an account, new external forwarding, new app password,
              two-factor login turned off
  domain      server IP on a blocklist (administrators), DNS records of a domain that worked and now fail

Alerts with "domains" set go to administrators and to domain admins of those domains; None means server-wide
(administrators only).
"""
import re
import time
import traceback

from i18n import Later

S = None  # server module (query helpers)
HOME = ""  # HOME_COUNTRY in .env, set by bind()

QUEUE_MIN = 40               # never alert below this many queued messages
FAILED_SERVER_MIN = 400      # failed sign-ins in 15 minutes, server-wide (a busy small server peaks around 150-200)
FAILED_DOMAIN_MIN = 150      # failed sign-ins on real mailboxes of one domain in 15 minutes
TARGET_MIN = 150             # failed sign-ins on one mailbox in an hour
SEND_MIN = 30                # messages sent by one account in an hour
OUTSPAM_MIN = 3              # outgoing messages flagged as spam in an hour
BAD_ACTIONS = ("reject", "add header", "rewrite subject", "soft reject")
STATE_KINDS = {"queue", "container", "dnsbl", "dns", "logins", "target", "export"}  # lasting problems get a "back to normal" note
DNS_CHECKS = {"MX", "SPF", "DKIM", "DMARC", "MTA-STS"}


def bind(server_module):
    global S, HOME
    S = server_module
    HOME = getattr(server_module, "HOME_COUNTRY", "")


class _W:
    def __init__(self, start, end):
        self.start, self.end = int(start), int(end)
        self.filter = f"_time:[{S.fmt(self.start)}, {S.fmt(self.end)})"


_NOW = None  # the moment being checked (set by detect); lets the rules be replayed against the past


def logs(seconds, query, end=None, offset=0):
    end = (end or _NOW or time.time()) - offset
    return S.logs_rows(_W(end - seconds, end), query)


def n(v):
    return S.num(v)


def lq(s):
    return S.q(s)


def alert(kind, key, severity, title, summary, facts=(), advice=(), domains=None, view="signins&tab=in"):
    """advice: the steps to take, in order."""
    return {"kind": kind, "key": key, "severity": severity, "title": title, "summary": summary,
            "facts": [[a, b if isinstance(b, str) else str(b)] for a, b in facts if b not in (None, "")], "advice": [advice] if isinstance(advice, str) and advice else list(advice),
            "domains": domains, "view": view, "state": kind in STATE_KINDS}


def dom_of(addr):
    return (addr or "").rsplit("@", 1)[-1].lower()


def top(rows, field, count="n", k=3):
    return ", ".join(f"{r.get(field) or '?'} ({n(r.get(count))})" for r in rows[:k])


# ---------------------------------------------------------------- disruption

def queue(now):
    vals = {m.get("queue"): v for m, v in S.prom_vector("mailcow_postfix_queue_messages")}
    total = sum(vals.values())
    if total < QUEUE_MIN / 2:
        return []
    normal = S.prom_value("quantile_over_time(0.95, sum(mailcow_postfix_queue_messages)[7d])")
    before = S.prom_vector("sum(mailcow_postfix_queue_messages)", at=int(now - 1800))
    before = before[0][1] if before else 0
    high = total >= max(QUEUE_MIN, 3 * normal)
    growing = total >= QUEUE_MIN / 2 and total - before >= 25
    if not (high or growing):
        return []
    why = logs(3600, 'service:postfix status:deferred | extract_regexp "status=deferred \\((?P<why>[^)]{1,90})" '
                     '| stats by (why) count() n | sort by (n desc) | limit 3')
    to = logs(3600, 'service:postfix status:deferred | extract_regexp "@(?P<dest>[^>,]+)" from to '
                    '| stats by (dest) count() n | sort by (n desc) | limit 3')
    return [alert("queue", "queue", "critical" if total >= max(200, 6 * normal) else "warning",
                  Later("Mail queue is growing: {total} messages waiting", total=int(total)) if growing and not high else Later("Mail queue is unusually long: {total} messages waiting", total=int(total)),
                  Later("Outgoing or incoming mail is piling up instead of being delivered."),
                  [(Later("Waiting now"), int(total)), (Later("30 minutes ago"), int(before)), (Later("Normal (95% of last week)"), int(normal)),
                   (Later("Deferred"), int(vals.get("deferred", 0))), (Later("Active"), int(vals.get("active", 0))), (Later("On hold"), int(vals.get("hold", 0))),
                   (Later("Main reasons for delay"), top(why, "why")), (Later("Main destinations"), top(to, "dest"))],
                  [Later("Look at the reasons above. One server refusing mail usually solves itself."),
                   Later("Many messages to many places can mean a stolen account sends spam: check who sent them."),
                   Later("If so, change that mailbox's password and delete its messages from the queue.")], None, "server")]


def containers(now):
    stopped = S.prom_vector('max by (container) (max_over_time(mailcow_container_running{stack="mailcow"}[10m])) == 0 '
                            'and max by (container) (max_over_time(mailcow_container_running{stack="mailcow"}[3h])) == 1')
    out = []
    for m, _ in stopped:
        name = m.get("container", "?")
        short = re.sub(r"^mailcowdockerized-|-mailcow-\d+$|-\d+$", "", name)
        out.append(alert("container", f"container:{name}", "critical", Later("Mail server service stopped: {short}", short=short),
                         Later("The {short} container has not been running for at least 10 minutes. Parts of mail service may be "
                            "down.", short=short),
                         [(Later("Container"), name)],
                         [Later("Run docker compose ps in /opt/mailcow-dockerized on the server to see its state."),
                          Later("Start it again with docker compose up -d.")], None, "server&tab=services"))
    return out


# ---------------------------------------------------------------- attacks

def login_surges(now):
    out = []
    rows = logs(900, "service:login result:failed | stats sum(n) v, count_uniq(client_ip) ips")
    v = n(rows[0].get("v")) if rows else 0
    if v >= FAILED_SERVER_MIN / 2:
        avg = logs(7 * 86400, "service:login result:failed | stats by (_time:15m) sum(n) v | stats avg(v) a", end=now - 900)
        normal = n(avg[0].get("a")) if avg else 0
        if v >= max(FAILED_SERVER_MIN, 4 * normal):
            ips = logs(900, "service:login result:failed | stats by (client_ip, country) sum(n) n | sort by (n desc) | limit 3")
            users = logs(900, "service:login result:failed | stats by (user) sum(n) n | sort by (n desc) | limit 3")
            out.append(alert("logins", "logins:server", "warning", Later("Sign-in attack: {n} failed sign-ins in 15 minutes", n=int(v)),
                             Later("Far more failed sign-ins than normal, usually a password-guessing campaign."),
                             [(Later("Failed in 15 minutes"), int(v)), (Later("Normal per 15 minutes"), round(normal)), (Later("Attacking IPs"), int(n(rows[0].get("ips")))),
                              (Later("Top sources"), ", ".join(f"{r.get('client_ip')} {r.get('country') or ''} ({n(r.get('n'))})" for r in ips)),
                              (Later("Most tried usernames"), top(users, "user"))],
                             [Later("Nothing urgent: the worst addresses are blocked automatically."),
                              Later("Make sure the mailboxes above have long passwords and two-factor login."),
                              Later("Watch for an alert about a break-in.")]))
    rows = logs(900, 'service:login result:failed known_user:yes | extract_regexp "@(?P<dom>[^@]+)$" from user '
                     f'| stats by (dom) sum(n) v | filter v:>={FAILED_DOMAIN_MIN // 2}')
    for r in rows:
        dom, v = (r.get("dom") or "").lower(), n(r.get("v"))
        avg = logs(7 * 86400, f'service:login result:failed known_user:yes user:~{lq("@" + re.escape(dom) + "$")} '
                              "| stats by (_time:15m) sum(n) v | stats avg(v) a", end=now - 900)
        normal = n(avg[0].get("a")) if avg else 0
        if v >= max(FAILED_DOMAIN_MIN, 4 * normal):
            users = logs(900, f'service:login result:failed user:~{lq("@" + re.escape(dom) + "$")} | stats by (user) sum(n) n | sort by (n desc) | limit 3')
            out.append(alert("logins", f"logins:{dom}", "warning", Later("Sign-in attack on {dom}: {n} failed sign-ins in 15 minutes", dom=dom, n=int(v)),
                             Later("Someone is guessing passwords for mailboxes in {dom}, far more than normal.", dom=dom),
                             [(Later("Failed in 15 minutes"), int(v)), (Later("Normal per 15 minutes"), round(normal)), (Later("Accounts tried"), top(users, "user"))],
                             [Later("Make sure these mailboxes have long passwords and two-factor login."), Later("Watch for an alert about a break-in.")], [dom]))
    return out


def targeted(now):
    out = []
    rows = logs(3600, f"service:login result:failed known_user:yes | stats by (user) sum(n) v, count_uniq(client_ip) ips | filter v:>={TARGET_MIN}")
    for r in rows:
        user, v = (r.get("user") or "").lower(), n(r.get("v"))
        hist = logs(7 * 86400, f"service:login result:failed user:={lq(user)} | stats by (_time:1h) sum(n) v | stats quantile(0.95, v) p",
                    end=now - 3600)
        normal = n(hist[0].get("p")) if hist else 0
        if v >= max(TARGET_MIN, 3 * normal):
            out.append(alert("target", f"target:{user}", "warning", Later("Password attack on {user}", user=user),
                             Later("{n} failed sign-ins on this mailbox in the last hour, from {ips} addresses.", n=int(v), ips=int(n(r.get('ips')))),
                             [(Later("Failed in the last hour"), int(v)), (Later("Normal busy hour"), round(normal))],
                             [Later("Make sure the password is long and used nowhere else."), Later("Turn on two-factor login.")], [dom_of(user)]))
    return out


# ---------------------------------------------------------------- compromise

def guessed(now):
    out = []
    rows = logs(7200, "service:login known_user:yes | stats by (user, client_ip, country, as_name) "
                      "sum(n) if (result:failed) failed, sum(n) if (result:success) ok | filter failed:>=5")
    for r in rows:
        if not n(r.get("ok")):
            continue
        user, ip = (r.get("user") or "").lower(), r.get("client_ip") or ""
        seen = logs(30 * 86400, f"service:login result:success user:={lq(user)} client_ip:={lq(ip)} | stats sum(n) v", end=now - 7200)
        if seen and n(seen[0].get("v")):
            continue  # the owner's usual device after a few typos
        out.append(alert("compromise", f"guessed:{user}:{ip}", "critical", Later("Possible break-in: {user}", user=user),
                         Later("A sign-in succeeded right after repeated failures, from an address this account has not used "
                            "before."),
                         [(Later("Address"), ip), (Later("Country"), r.get("country")), (Later("Network"), r.get("as_name")),
                          (Later("Failed first"), int(n(r.get("failed")))), (Later("Then succeeded"), int(n(r.get("ok"))))],
                         [Later("Ask the owner of {user} whether it was them.", user=user), Later("If not, change the password and remove its app passwords."),
                          Later("Look for new forwarding and filter rules, which keep working after a new password."),
                          Later("Turn on two-factor login.")], [dom_of(user)]))
    return out


def new_country(now):
    out = []
    rows = logs(1800, f"service:login result:success country:!{HOME} "
                      "| stats by (user, country) sum(n) n, max(client_ip) ip, max(as_name) net, max(source) via")
    for r in rows:
        user, cc = (r.get("user") or "").lower(), r.get("country") or ""
        if not user or not cc:
            continue
        seen = logs(60 * 86400, f"service:login result:success user:={lq(user)} country:={lq(cc)} | stats sum(n) v", end=now - 1800)
        if seen and n(seen[0].get("v")):
            continue
        out.append(alert("compromise", f"country:{user}:{cc}", "warning", Later("Sign-in from a new country for {user}: {country_name}", user=user, country_name=S.country_name(cc)),
                         Later("This account signed in successfully from a country it has not used in the last 60 days."),
                         [(Later("Country"), S.country_name(cc)), (Later("Address"), r.get("ip")), (Later("Network"), r.get("net")), (Later("Protocol"), r.get("via")),
                          (Later("Sign-ins"), int(n(r.get("n"))))],
                         [Later("Nothing to do if the owner is travelling or uses a VPN."), Later("Otherwise change the password and remove the app passwords "
                                                               "now.")],
                         [dom_of(user)]))
    return out


def sending(now):
    out = []
    bad = " OR ".join(f"action:={lq(a)}" for a in BAD_ACTIONS)
    rows = logs(3600, 'service:rspamd "user: " | extract_regexp "user: (?P<auth>[^,]+)," '
                      f"| stats by (auth) count() n, count() if ({bad}) bad")
    for r in rows:
        user, sent, spam = (r.get("auth") or "").lower(), n(r.get("n")), n(r.get("bad"))
        if not user:
            continue
        if spam >= OUTSPAM_MIN:
            out.append(alert("compromise", f"outspam:{user}", "critical", Later("Account sending spam: {user}", user=user),
                             Later("{spam} of {sent} messages this account sent in the last hour were flagged as spam.", spam=int(spam), sent=int(sent)),
                             [(Later("Sent in the last hour"), int(sent)), (Later("Flagged as spam"), int(spam))],
                             [Later("Change the password of {user} and remove its app passwords: it was probably stolen.", user=user),
                              Later("Delete its messages from the mail queue."), Later("Consider disabling the mailbox until it is sorted.")], [dom_of(user)], "mail"))
        if sent >= SEND_MIN:
            hist = logs(30 * 86400, f'service:rspamd "user: {user}," | stats by (_time:1h) count() v | stats max(v) m', end=now - 3600)
            usual = n(hist[0].get("m")) if hist else 0
            if sent >= max(SEND_MIN, 10 * usual):
                out.append(alert("compromise", f"burst:{user}", "critical", Later("Unusual sending from {user}", user=user),
                                 Later("{sent} messages in the last hour; this account's busiest hour in the last 30 days was "
                                    "{usual}.", sent=int(sent), usual=int(usual)),
                                 [(Later("Sent in the last hour"), int(sent)), (Later("Busiest hour before"), int(usual))],
                                 [Later("Ask the owner of {user} whether they are sending a mailing.", user=user),
                                  Later("If not, change the password and remove the app passwords now."), Later("Delete its messages from the mail queue.")], [dom_of(user)], "mail"))
    return out


def account_changes(now):
    """New external forwarding, new app passwords, two-factor login turned off (hourly mailcow export)."""
    if not S.prom_vector("count(mailcow_mailbox_tfa offset 2h)"):
        return []  # no data two hours ago: cannot tell what is new
    out = []
    for m, _ in S.prom_vector("mailcow_alias_external_forward unless mailcow_alias_external_forward offset 2h"):
        addr, target = m.get("address", "?"), m.get("target", "?")
        out.append(alert("compromise", f"forward:{addr}:{target}", "warning", Later("New forwarding to outside: {addr}", addr=addr),
                         Later("Mail to {addr} is now also forwarded to {target}, outside this server.", addr=addr, target=target),
                         [(Later("Address"), addr), (Later("Forwards to"), target)],
                         [Later("Ask the owner whether they asked for it."), Later("If not, remove it and change the password: it is a way to "
                                                               "keep reading mail after a break-in.")],
                         [m.get("domain") or dom_of(addr)], "mailboxes&show=forwards"))
    for m, v in S.prom_vector("mailcow_mailbox_app_passwords > (mailcow_mailbox_app_passwords offset 2h)"):
        box = m.get("mailbox", "?")
        out.append(alert("compromise", f"apppw:{box}:{int(v)}", "warning", Later("New app password: {box}", box=box),
                         Later("An app password was created for this mailbox. App passwords bypass two-factor login."),
                         [(Later("Mailbox"), box), (Later("App passwords now"), int(v))],
                         [Later("Nothing to do if the owner set up a new mail app."), Later("Otherwise remove it and change the password.")],
                         [m.get("domain") or dom_of(box)], "mailboxes&tab=all"))
    for m, _ in S.prom_vector("(mailcow_mailbox_tfa == 0) and (mailcow_mailbox_tfa offset 2h == 1)"):
        box = m.get("mailbox", "?")
        out.append(alert("compromise", f"tfaoff:{box}:{int(now // 86400)}", "warning", Later("Two-factor login turned off: {box}", box=box),
                         Later("Two-factor login for this mailbox was switched off in the last two hours."),
                         [(Later("Mailbox"), box)], [Later("Ask the owner whether they did this."), Later("If not, change the password and turn it back on.")],
                         [m.get("domain") or dom_of(box)], "mailboxes&tab=all"))
    return out


# ---------------------------------------------------------------- domains and reputation

def blocklists(now):
    out = []
    for m, _ in S.prom_vector("max by (ip, list) (last_over_time(mailcow_dnsbl_listed[2h])) == 1"):
        ip, bl = m.get("ip", "?"), m.get("list", "?")
        out.append(alert("dnsbl", f"dnsbl:{ip}:{bl}", "critical", Later("Server listed on {bl}", bl=bl),
                         Later("The server's address {ip} is on the {bl} blocklist, so other servers may refuse its mail.", ip=ip, bl=bl),
                         [(Later("Address"), ip), (Later("Blocklist"), bl)],
                         [Later("Find the cause first, usually an account that sends spam, and stop it."),
                          Later("Then ask for removal on the blocklist's website.")], None, "server"))
    return out


def dns(now):
    out = []
    broke = S.prom_vector("max by (domain, check) (last_over_time(mailcow_dns_check[2h])) == 0 "
                          "and max by (domain, check) (max_over_time(mailcow_dns_check[3d] offset 2h)) == 2")
    details = {(m.get("domain"), m.get("check")): m.get("detail", "") for m, _ in
               S.prom_vector("last_over_time(mailcow_dns_check[2h]) == 0")}
    for m, _ in broke:
        dom, check = m.get("domain", "?"), m.get("check", "?")
        if check not in DNS_CHECKS:
            continue
        out.append(alert("dns", f"dns:{dom}:{check}", "critical" if check in ("MX", "SPF") else "warning",
                         Later("{check} record of {dom} stopped working", check=check, dom=dom),
                         Later("The {check} record of {dom} was correct before and now fails. That happens when DNS is changed "
                            "by mistake, or when someone takes over the domain or its DNS account.", check=check, dom=dom),
                         [(Later("Domain"), dom), (Later("Check"), check), (Later("Problem"), details.get((dom, check), ""))],
                         [Later("Check the domain's DNS at its provider and put the record back."),
                          Later("If nobody changed it, change the passwords of the DNS and registrar accounts.")],
                         [dom], "domains&show=fix"))
    return out


RULES = [queue, containers, login_surges, targeted, guessed, new_country, sending, account_changes, blocklists, dns]


def detect(now=None, log=print):
    global _NOW
    now = _NOW = now or time.time()
    out = []
    for rule in RULES:
        try:
            out.extend(rule(now))
        except Exception:
            log(f"alert rule {rule.__name__} failed:")
            traceback.print_exc()
    _NOW = None
    return out


def in_scope(a, role, domains):
    if role == "admin":
        return True
    if role != "domainadmin" or a["domains"] is None:
        return False
    return bool(set(a["domains"]) & set(domains or []))


EXAMPLES = [
    alert("compromise", "example:1", "critical", Later("Possible break-in: {user}", user="anna@example.org"),
          "A sign-in succeeded right after repeated failures, from an address this account has not used before.",
          [("Address", "203.0.113.7"), ("Country", "Example country"), ("Failed first", 23), ("Then succeeded", 1)],
          ["Ask the owner whether it was them.", "If not, change the password and remove its app passwords.", "Turn on two-factor login."], ["example.org"]),
    alert("queue", "example:2", "warning", Later("Mail queue is growing: {total} messages waiting", total=64),
          "Outgoing or incoming mail is piling up instead of being delivered.",
          [("Waiting now", 64), ("30 minutes ago", 12), ("Normal (95% of last week)", 2)],
          ["Look at the reasons for the delay under Server."], None, "server"),
]
