#!/usr/bin/env python3
"""Generates the provisioned Grafana dashboards. Usage: build_dashboards.py <output dir>"""
import json
import os
import sys

# Two-letter code of the country users normally sign in from (HOME_COUNTRY in .env); others count as "abroad".
HOME_COUNTRY = os.environ.get("HOME_COUNTRY", "").strip().upper()
if len(HOME_COUNTRY) != 2:
    sys.exit("Set HOME_COUNTRY in .env to a two-letter country code, e.g. HOME_COUNTRY=DE")

VL = {"type": "victoriametrics-logs-datasource", "uid": "victorialogs"}
VM = {"type": "prometheus", "uid": "victoriametrics"}
BARS = {"custom": {"drawStyle": "bars", "fillOpacity": 70, "stacking": {"mode": "normal"}, "lineWidth": 0}}
LINES = {"custom": {"drawStyle": "line", "fillOpacity": 10, "lineWidth": 2, "showPoints": "never"}}
STACKED = {"custom": {"drawStyle": "line", "fillOpacity": 40, "lineWidth": 1, "showPoints": "never", "stacking": {"mode": "normal"}}}
TO_DOMAIN = '| extract_regexp "@(?P<domain>[^@]+)$" from to'
USER_DOMAIN = '| extract_regexp "@(?P<domain>[^@]+)$" from user'
FROM_DOMAIN = '| extract_regexp "@(?P<domain>[^@]+)$" from "from"'
INBOUND = 'service:postfix status:sent "relay=dovecot"'
OUTBOUND = 'service:postfix status:sent -"relay=dovecot"'
FAILED = "service:login result:failed"
SUCCESS = "service:login result:success"


class Board:
    def __init__(self, uid, title, default_from, variables=None):
        self.uid, self.title, self.default_from = uid, title, default_from
        self.variables = variables or []
        self.panels, self.y = [], 0
        self.x, self.row_height = 0, 0

    def row(self, title):
        self.newline()
        self.panels.append({"id": len(self.panels) + 1, "type": "row", "title": title, "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.y += 1

    def newline(self):
        self.y += self.row_height
        self.x, self.row_height = 0, 0

    def add(self, title, kind, ds, targets, w, h, description="", unit=None, custom=None, options=None,
            transformations=None, overrides=None, minimum=None, maximum=None, thresholds=None):
        if self.x + w > 24:
            self.newline()
        defaults = {}
        if unit:
            defaults["unit"] = unit
        if minimum is not None:
            defaults["min"] = minimum
        if maximum is not None:
            defaults["max"] = maximum
        if thresholds:
            defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
        if custom:
            defaults.update(custom)
        panel = {
            "id": len(self.panels) + 1, "title": title, "type": kind, "datasource": ds, "description": description,
            "gridPos": {"x": self.x, "y": self.y, "w": w, "h": h}, "targets": targets,
            "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
        }
        if options:
            panel["options"] = options
        if transformations:
            panel["transformations"] = transformations
        self.panels.append(panel)
        self.x += w
        self.row_height = max(self.row_height, h)

    def render(self):
        return {
            "uid": self.uid, "title": self.title, "schemaVersion": 39, "editable": True, "tags": ["mail"],
            "time": {"from": self.default_from, "to": "now"}, "refresh": "5m", "timezone": "browser",
            "links": [{"type": "dashboards", "tags": ["mail"], "asDropdown": False, "title": "Mail dashboards",
                       "includeVars": False, "keepTime": True, "targetBlank": False, "icon": "external link"}],
            "templating": {"list": self.variables}, "panels": self.panels,
        }


def letters(n):
    return chr(65 + n)


def log_range(*queries):
    """Each query is (expr, legend)."""
    return [{"refId": letters(i), "datasource": VL, "queryType": "statsRange", "expr": e, "legendFormat": l, "editorMode": "code"}
            for i, (e, l) in enumerate(queries)]


def log_stat(expr):
    return [{"refId": "A", "datasource": VL, "queryType": "stats", "expr": expr, "legendFormat": "", "editorMode": "code"}]


def prom(*queries, instant=False, table=False):
    out = []
    for i, (e, l) in enumerate(queries):
        t = {"refId": letters(i), "datasource": VM, "expr": e, "legendFormat": l}
        if instant:
            t.update(instant=True, range=False)
        if table:
            t["format"] = "table"
        out.append(t)
    return out


def table_tx(rename, sort_by, order=None, hide=()):
    """Turns a stats query into columns. `rename` maps label names to headings."""
    exclude = {"Time": True, "__name__": True}
    exclude.update({h: True for h in hide})
    index = {name: i for i, name in enumerate(order)} if order else {}
    return [
        {"id": "labelsToFields", "options": {"mode": "columns"}},
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {"excludeByName": exclude, "renameByName": rename, "indexByName": index}},
        {"id": "sortBy", "options": {"sort": [{"field": sort_by, "desc": True}]}},
    ]


def stat(board, title, ds, targets, w=4, h=4, unit=None, description="", thresholds=None):
    board.add(title, "stat", ds, targets, w, h, unit=unit, description=description, thresholds=thresholds,
              custom={"noValue": "0"} if thresholds else {"noValue": "0", "color": {"mode": "fixed", "fixedColor": "blue"}},
              options={"reduceOptions": {"calcs": ["lastNotNull"], "values": False, "fields": ""},
                       "graphMode": "none", "colorMode": "value", "textMode": "value", "justifyMode": "center"})


def bar_top(board, title, expr, w, h, description=""):
    board.add(title, "barchart", VL, log_stat(expr), w, h, description=description,
              transformations=table_tx({}, "Value"), custom={"color": {"mode": "palette-classic"}},
              options={"orientation": "horizontal", "showValue": "auto", "xTickLabelRotation": 0, "barWidth": 0.8,
                       "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                       "tooltip": {"mode": "single"}})


def login_security():
    b = Board("login-security", "Login security", "now-7d")
    stat(b, "Failed attempts", VL, log_stat(f"{FAILED} | stats sum(n) v"))
    stat(b, "Attacking IPs", VL, log_stat(f"{FAILED} | stats count_uniq(client_ip) v"))
    stat(b, "Countries", VL, log_stat(f"{FAILED} | stats count_uniq(country) v"))
    stat(b, "Usernames tried", VL, log_stat(f"{FAILED} | stats count_uniq(user) v"))
    stat(b, "Failures on real mailboxes", VL, log_stat(f"{FAILED} known_user:yes | stats sum(n) v"),
         description="Failed logins using the exact address of an existing mailbox. Can include people mistyping a password.",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}])
    stat(b, f"IPs banned by {HOST_NAME}", VL, log_stat('service:netfilter "Banning" | stats count() v'),
         description="Bans applied by the server's netfilter container. Low compared with failed attempts because attacks are spread across many IPs.")

    b.add("Where failed logins come from", "geomap", VL, log_stat(f"{FAILED} country:!unknown | stats by (country) sum(n) v"), 14, 13,
          transformations=[{"id": "labelsToFields", "options": {"mode": "columns"}}, {"id": "merge", "options": {}}],
          options={"view": {"id": "zero", "lat": 20, "lon": 10, "zoom": 1},
                   "basemap": {"type": "default", "name": "Basemap"},
                   "controls": {"showZoom": True, "mouseWheelZoom": False, "showAttribution": True},
                   "tooltip": {"mode": "details"},
                   "layers": [{"type": "markers", "name": "Failed logins", "tooltip": True,
                               "location": {"mode": "lookup", "lookup": "country", "gazetteer": "public/gazetteer/countries.json"},
                               "config": {"showLegend": False,
                                          "style": {"size": {"field": "Value", "fixed": 5, "min": 4, "max": 30},
                                                    "color": {"fixed": "red"}, "opacity": 0.5,
                                                    "symbol": {"mode": "fixed", "fixed": "img/icons/marker/circle.svg"}}}}]})
    bar_top(b, "Top countries", f"{FAILED} | stats by (country) sum(n) v | sort by (v) desc | limit 12", 10, 13)

    b.add("Failed logins by protocol", "timeseries", VL, log_range((f"{FAILED} | stats by (source) sum(n) v", "{{source}}")), 12, 8, custom=BARS)
    b.add("Successful logins vs bans", "timeseries", VL,
          log_range((f"{SUCCESS} | stats sum(n) v", "successful logins"), ('service:netfilter "Banning" | stats count() v', "IPs banned")), 12, 8, custom=BARS)

    b.add("Top attacking IPs", "table", VL,
          log_stat(f"{FAILED} | stats by (client_ip, country, as_name) sum(n) v | sort by (v) desc | limit 25"), 12, 11,
          transformations=table_tx({"client_ip": "IP", "country": "Country", "as_name": "Network", "Value": "Attempts"}, "Attempts",
                                   ["client_ip", "country", "as_name", "Value"]))
    b.add("Most-used usernames", "table", VL,
          log_stat(f"{FAILED} | stats by (user, known_user) sum(n) v | sort by (v) desc | limit 25"), 12, 11,
          transformations=table_tx({"user": "Username", "known_user": "Real mailbox", "Value": "Attempts"}, "Attempts",
                                   ["user", "known_user", "Value"]))
    b.add("Attacking networks", "table", VL,
          log_stat(f"{FAILED} | stats by (as_name, asn, country) sum(n) v | sort by (v) desc | limit 20"), 12, 9,
          transformations=table_tx({"as_name": "Network", "asn": "ASN", "country": "Country", "Value": "Attempts"}, "Attempts",
                                   ["as_name", "asn", "country", "Value"]))
    b.add("Successful logins from foreign networks", "table", VL,
          log_stat(f"{SUCCESS} country:!{HOME_COUNTRY} | stats by (user, country, as_name, source) sum(n) v | sort by (v) desc | limit 25"), 12, 9,
          description="Based on where each network is registered. Includes phone carriers registered abroad, VPNs, and mail apps that connect from their own servers, so check anything unfamiliar rather than assuming a break-in.",
          transformations=table_tx({"user": "Mailbox", "country": "Country", "as_name": "Network", "source": "Protocol", "Value": "Logins"}, "Logins",
                                   ["user", "country", "as_name", "source", "Value"]))
    return b


def mail_traffic():
    b = Board("mail-traffic", "Mail traffic and domains", "now-7d")
    stat(b, "Delivered to mailboxes", VL, log_stat(f"{INBOUND} | stats count() v"))
    stat(b, "Sent out", VL, log_stat(f"{OUTBOUND} | stats count() v"))
    stat(b, "Rejected, incl. greylisting", VL, log_stat("service:postfix status:rejected | stats count() v"))
    stat(b, "Deferred", VL, log_stat("service:postfix status:deferred | stats count() v"))
    stat(b, "Bounced", VL, log_stat("service:postfix status:bounced | stats count() v"))
    stat(b, "Data accepted", VL, log_stat('service:postfix program:"postfix/qmgr" "size=" | extract "size=<size>," | stats sum(size) v'), unit="bytes",
         description="From the queue manager's size= field. Slightly high if deferred messages are retried.")

    b.row("Domains")
    b.add("Messages delivered per recipient domain", "timeseries", VL,
          log_range((f"{INBOUND} {TO_DOMAIN} | stats by (domain) count() v", "{{domain}}")), 12, 9, custom=BARS)
    b.add("Messages submitted per domain", "timeseries", VL,
          log_range((f"{SUCCESS} source:smtp {USER_DOMAIN} | stats by (domain) sum(n) v", "{{domain}}")), 12, 9, custom=BARS,
          description="Authenticated SMTP logins that submitted mail, by the mailbox's domain.")
    b.add("Recipient domains", "table", VL,
          log_stat(f"{INBOUND} {TO_DOMAIN} | stats by (domain) count() v | sort by (v) desc | limit 30"), 8, 11,
          transformations=table_tx({"domain": "Domain", "Value": "Messages"}, "Messages", ["domain", "Value"]))
    b.add("Busiest mailboxes", "table", VL,
          log_stat(f"{INBOUND} | stats by (to) count() v | sort by (v) desc | limit 30"), 8, 11,
          transformations=table_tx({"to": "Mailbox", "Value": "Messages"}, "Messages", ["to", "Value"]))
    b.add("Top sender domains", "table", VL,
          log_stat(f'service:postfix program:"postfix/qmgr" from:* {FROM_DOMAIN} | stats by (domain) count() v | sort by (v) desc | limit 30'), 8, 11,
          description="Domains in the envelope sender, for both inbound and outbound mail.",
          transformations=table_tx({"domain": "Domain", "Value": "Messages"}, "Messages", ["domain", "Value"]))

    b.row("Volume and delivery")
    b.add("Messages in and out", "timeseries", VL,
          log_range((f"{INBOUND} | stats count() v", "delivered to mailboxes"), (f"{OUTBOUND} | stats count() v", "sent out")), 12, 8, custom=BARS)
    b.add("Data accepted", "timeseries", VL,
          log_range(('service:postfix program:"postfix/qmgr" "size=" | extract "size=<size>," | stats sum(size) v', "bytes")), 12, 8, custom=BARS, unit="bytes")
    b.add("Delivery status", "timeseries", VL,
          log_range(("service:postfix status:* | stats by (status) count() v", "{{status}}")), 12, 8, custom=BARS)
    b.add("Delivery time", "timeseries", VL,
          log_range(('service:postfix status:sent | extract "delay=<delay>," | stats quantile(0.5, delay) v', "median"),
                    ('service:postfix status:sent | extract "delay=<delay>," | stats quantile(0.95, delay) v', "95th percentile")),
          12, 8, custom={"custom": {**LINES["custom"], "scaleDistribution": {"type": "log", "log": 10}}}, unit="s",
          description="Log scale, because a message retried for days would otherwise flatten everything else.")

    b.row("Rejections and spam")
    b.add("Why mail was rejected", "table", VL,
          log_stat('service:postfix status:rejected | extract_regexp "(?:reject: [A-Z]+ from [^ ]+: |milter-reject: [A-Z-]+ from [^ ]+: )(?:[0-9]{3} )?(?:[0-9.]+ )?(?:<[^>]*>: )?(?P<reason>[^;]+)" | stats by (reason) count() v | sort by (v) desc | limit 15'), 12, 10,
          overrides=[{"matcher": {"id": "byName", "options": "Messages"}, "properties": [{"id": "custom.width", "value": 90}]}],
          transformations=table_tx({"reason": "Reason", "Value": "Messages"}, "Messages", ["reason", "Value"]))
    b.add("Rspamd verdicts", "timeseries", VL,
          log_range(("service:rspamd action:* | stats by (action) count() v", "{{action}}")), 12, 10, custom=BARS)
    b.add("Median spam score", "timeseries", VL,
          log_range(("service:rspamd score:range(-100, 100) | stats quantile(0.5, score) v", "median score")), 12, 8, custom=LINES,
          description="Ignores the server's own allow and block list scores, which reach into the thousands.")
    b.add("Outbound destinations", "table", VL,
          log_stat(f"{OUTBOUND} {TO_DOMAIN} | stats by (domain) count() v | sort by (v) desc | limit 15"), 12, 8,
          transformations=table_tx({"domain": "Domain", "Value": "Messages"}, "Messages", ["domain", "Value"]))
    return b


def mailboxes():
    def var(name, label, query):
        return {"name": name, "label": label, "type": "query", "datasource": VM, "refresh": 2, "sort": 1,
                "query": {"query": query, "refId": name}, "definition": query,
                "multi": True, "includeAll": True, "allValue": ".*",
                "current": {"selected": True, "text": ["All"], "value": ["$__all"]}}
    b = Board("mailboxes", "Mailboxes and quotas", "now-30d", variables=[
        var("domain", "Domain", "label_values(mailcow_mailbox_used_bytes, domain)"),
        var("mailbox", "Mailbox", "label_values(mailcow_mailbox_used_bytes{domain=~\"$domain\"}, mailbox)"),
    ])
    used = "mailcow_mailbox_used_bytes"
    quota = "mailcow_mailbox_quota_bytes"
    pct = f"100 * {used} / ({quota} > 0)"
    stat(b, "Mailboxes", VM, prom((f"count({used})", ""), instant=True))
    stat(b, "Storage used", VM, prom((f"sum({used})", ""), instant=True), unit="bytes")
    stat(b, "Messages", VM, prom(("sum(mailcow_mailbox_messages)", ""), instant=True))
    stat(b, "Domains", VM, prom(("count(mailcow_domain_active)", ""), instant=True))
    stat(b, "Mailboxes over 80%", VM, prom((f"count(({pct}) > 80) or vector(0)", ""), instant=True),
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}])
    stat(b, "Mailboxes over 95%", VM, prom((f"count(({pct}) > 95) or vector(0)", ""), instant=True),
         thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}])

    gauge = {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "gradient", "valueDisplayMode": "text"}}
    b.add("Mailbox usage against quota", "table", VM,
          prom((used, ""), (quota, ""), (pct, ""), ("mailcow_mailbox_messages", ""), instant=True, table=True), 24, 14,
          transformations=[
              {"id": "joinByField", "options": {"byField": "mailbox", "mode": "outer"}},
              {"id": "organize", "options": {
                  "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Time 3": True, "Time 4": True,
                                    "__name__": True, "__name__ 1": True, "__name__ 2": True, "__name__ 3": True, "__name__ 4": True,
                                    "domain 2": True, "domain 3": True, "domain 4": True,
                                    "instance": True, "job": True},
                  "renameByName": {"mailbox": "Mailbox", "domain 1": "Domain", "domain": "Domain", "Value #A": "Used", "Value #B": "Quota",
                                   "Value #C": "Usage", "Value #D": "Messages"},
                  "indexByName": {"mailbox": 0, "domain 1": 1, "Value #A": 2, "Value #B": 3, "Value #C": 4, "Value #D": 5}}},
              {"id": "sortBy", "options": {"sort": [{"field": "Usage", "desc": True}]}},
          ],
          overrides=[
              {"matcher": {"id": "byName", "options": "Used"}, "properties": [{"id": "unit", "value": "bytes"}]},
              {"matcher": {"id": "byName", "options": "Quota"}, "properties": [{"id": "unit", "value": "bytes"}]},
              {"matcher": {"id": "byName", "options": "Usage"}, "properties": [
                  {"id": "unit", "value": "percent"}, {"id": "min", "value": 0}, {"id": "max", "value": 100}, gauge,
                  {"id": "thresholds", "value": {"mode": "absolute", "steps": [
                      {"color": "green", "value": None}, {"color": "orange", "value": 80}, {"color": "red", "value": 95}]}}]},
          ],
          options={"showHeader": True, "cellHeight": "sm"})

    b.row("Quota usage over time (filtered by the Domain and Mailbox selectors)")
    picked = 'domain=~"$domain", mailbox=~"$mailbox"'
    b.add("Quota usage per mailbox", "timeseries", VM,
          prom((f"100 * max by (mailbox) ({used}{{{picked}}}) / (max by (mailbox) ({quota}{{{picked}}}) > 0)", "{{mailbox}}")),
          12, 9, custom=LINES, unit="percent", minimum=0, maximum=100,
          thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 80}, {"color": "red", "value": 95}],
          description="Used space as a share of each mailbox quota. Mailboxes without a quota are left out.")
    b.add("Used space and quota per mailbox", "timeseries", VM,
          prom((f"max by (mailbox) ({used}{{{picked}}})", "{{mailbox}} used"),
               (f"max by (mailbox) ({quota}{{{picked}}}) > 0", "{{mailbox}} quota")),
          12, 9, custom=LINES, unit="bytes",
          overrides=[{"matcher": {"id": "byRegexp", "options": ".* quota$"},
                      "properties": [{"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [8, 6]}},
                                     {"id": "custom.lineWidth", "value": 1}]}],
          description="Dashed lines are the quotas. Pick a few mailboxes with the Mailbox selector to compare them.")
    b.add("Domain quota usage", "timeseries", VM,
          prom((f'100 * sum by (domain) ({used}{{domain=~"$domain"}}) / (max by (domain) (mailcow_domain_quota_bytes{{domain=~"$domain"}}) > 0)', "{{domain}}")),
          12, 9, custom=LINES, unit="percent", minimum=0,
          description="All mailboxes of a domain against the domain total quota. Domains without a total quota are left out.")
    b.add("Free space per mailbox", "timeseries", VM,
          prom((f"(max by (mailbox) ({quota}{{{picked}}}) > 0) - max by (mailbox) ({used}{{{picked}}})", "{{mailbox}}")),
          12, 9, custom=LINES, unit="bytes",
          description="Quota minus used space. Falling lines show mailboxes that will fill up.")
    b.row("All mailboxes")
    b.add("Storage per domain over time", "timeseries", VM,
          prom((f"sum by (domain) ({used})", "{{domain}}")), 12, 9, custom=STACKED, unit="bytes")
    b.add("Storage per mailbox over time", "timeseries", VM,
          prom((f"topk(10, {used})", "{{mailbox}}")), 12, 9, custom=LINES, unit="bytes")
    b.add("Mailbox usage percentage over time", "timeseries", VM,
          prom((f"topk(10, {pct})", "{{mailbox}}")), 12, 9, custom=LINES, unit="percent", minimum=0, maximum=100)
    b.add("Messages per domain over time", "timeseries", VM,
          prom(("sum by (domain) (mailcow_mailbox_messages)", "{{domain}}")), 12, 9, custom=STACKED)
    b.add("Domains", "table", VM,
          prom((f"sum by (domain) ({used})", ""), ("count by (domain) (mailcow_mailbox_used_bytes)", ""),
               ("sum by (domain) (mailcow_mailbox_messages)", ""), ("sum by (domain) (mailcow_domain_aliases)", ""),
               ("sum by (domain) (mailcow_domain_quota_bytes)", ""), instant=True, table=True), 12, 11,
          transformations=[
              {"id": "joinByField", "options": {"byField": "domain", "mode": "outer"}},
              {"id": "organize", "options": {
                  "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Time 3": True, "Time 4": True, "Time 5": True},
                  "renameByName": {"domain": "Domain", "Value #A": "Used", "Value #B": "Mailboxes", "Value #C": "Messages",
                                   "Value #D": "Aliases", "Value #E": "Domain quota"},
                  "indexByName": {"domain": 0, "Value #A": 1, "Value #E": 2, "Value #B": 3, "Value #C": 4, "Value #D": 5}}},
              {"id": "sortBy", "options": {"sort": [{"field": "Used", "desc": True}]}},
          ],
          overrides=[{"matcher": {"id": "byRegexp", "options": "Used|Domain quota"}, "properties": [{"id": "unit", "value": "bytes"}]}])
    b.add("IMAP and POP3 activity per mailbox", "table", VL,
          log_stat(f"{SUCCESS} source:!smtp | stats by (user) sum(n) v | sort by (v) desc | limit 30"), 12, 11,
          description="Mailboxes missing from this list had no logins in the selected time range.",
          transformations=table_tx({"user": "Mailbox", "Value": "Logins"}, "Logins", ["user", "Value"]))
    account_security(b)
    return b


def dmarc():
    b = Board("dmarc", "DMARC reports", "now-90d")
    all_rows = "service:dmarc"
    failed = "service:dmarc result:fail"
    stat(b, "Messages reported", VL, log_stat(f"{all_rows} | stats sum(n) v"))
    stat(b, "Passed DMARC", VL, log_stat(f"{all_rows} result:pass | stats sum(n) v"),
         thresholds=[{"color": "green", "value": None}])
    stat(b, "Failed from other senders", VL, log_stat(f"{failed} own_server:no | stats sum(n) v"),
         description="Mail claiming to be from your domain, sent from elsewhere, that failed SPF and DKIM. Usually spoofing, but also forwarding and mailing lists.",
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}])
    stat(b, "Failed from this server", VL, log_stat(f"{failed} own_server:yes | stats sum(n) v"),
         description="Should be zero or close to it. Anything else suggests a DKIM or SPF problem on your own mail.",
         thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}])
    stat(b, "Reports from", VL, log_stat(f"{all_rows} | stats count_uniq(reporter) v"), description="Organisations that sent reports.")
    stat(b, "Sending networks", VL, log_stat(f"{all_rows} | stats count_uniq(as_name) v"))

    dmarc_diagnosis(b)
    b.row("Reports")
    b.add("Messages by result", "timeseries", VL,
          log_range((f"{all_rows} | stats by (result) sum(n) v", "{{result}}")), 12, 8, custom=BARS,
          description="Reports cover about a day each, so bars sit at the start of the reported day.")
    b.add("Messages by domain", "timeseries", VL,
          log_range((f"{all_rows} | stats by (domain) sum(n) v", "{{domain}}")), 12, 8, custom=BARS)

    b.add("Who sends mail as your domains", "table", VL,
          log_stat(f"{all_rows} | stats by (header_from, as_name, country, own_server, result) sum(n) v | sort by (v) desc | limit 30"), 24, 11,
          transformations=table_tx({"header_from": "From domain", "as_name": "Network", "country": "Country", "own_server": "This server", "result": "DMARC", "Value": "Messages"},
                                   "Messages", ["header_from", "as_name", "country", "own_server", "result", "Value"]))
    b.add("Failures from other senders", "table", VL,
          log_stat(f"{failed} own_server:no | stats by (header_from, source_ip, as_name, country, spf, dkim, disposition) sum(n) v | sort by (v) desc | limit 30"), 24, 11,
          transformations=table_tx({"header_from": "From domain", "source_ip": "IP", "as_name": "Network", "country": "Country", "spf": "SPF", "dkim": "DKIM", "disposition": "Action taken", "Value": "Messages"},
                                   "Messages", ["header_from", "source_ip", "as_name", "country", "spf", "dkim", "disposition", "Value"]))
    b.add("Failures from this server", "table", VL,
          log_stat(f"{failed} own_server:yes | stats by (header_from, reporter, spf, dkim, disposition) sum(n) v | sort by (v) desc | limit 15"), 12, 9,
          transformations=table_tx({"header_from": "From domain", "reporter": "Reported by", "spf": "SPF", "dkim": "DKIM", "disposition": "Action taken", "Value": "Messages"},
                                   "Messages", ["header_from", "reporter", "spf", "dkim", "disposition", "Value"]))
    b.add("Who reports to you", "table", VL,
          log_stat(f"{all_rows} | stats by (reporter) sum(n) v | sort by (v) desc | limit 15"), 12, 9,
          transformations=table_tx({"reporter": "Organisation", "Value": "Messages"}, "Messages", ["reporter", "Value"]))
    return b


# ---------------------------------------------------------------- health, delivery and threats

STATUS_MAP = [{"type": "value", "options": {
    "ok": {"text": "OK", "color": "green", "index": 0}, "info": {"text": "optional", "color": "text", "index": 1},
    "warning": {"text": "warning", "color": "orange", "index": 2}, "problem": {"text": "PROBLEM", "color": "red", "index": 3},
    "listed": {"text": "LISTED", "color": "red", "index": 4}, "clean": {"text": "clean", "color": "green", "index": 5},
    "running": {"text": "running", "color": "green", "index": 6}, "stopped": {"text": "STOPPED", "color": "red", "index": 7}}}]
COLORED = {"custom": {"cellOptions": {"type": "color-text"}, "align": "auto"}, "mappings": STATUS_MAP}
SCANNED = 'service:rspamd action:* -"RCVD_VIA_SMTP_AUTH"'
SPAMMY = SCANNED + ' action:in("add header", "rewrite subject", "reject")'
SMTP_OUT = 'service:postfix program:"postfix/smtp"'
THREAT_FILTERS = [
    ("viruses", '("CLAM_VIRUS" OR "VIRUS_FOUND")'),
    ("phishing", '("PHISHING" OR "PHISHED_OPENPHISH" OR "PHISHED_PHISHTANK")'),
    ("spoofing", '("DMARC_POLICY_REJECT" OR "DMARC_POLICY_QUARANTINE")'),
    ("dangerous attachments", '("BAD_FILE_EXT" OR "ARCHIVE_WITH_EXECUTABLE" OR "MIME_BAD_EXTENSION" OR "MIME_DOUBLE_BAD_EXTENSION" OR "OLETOOLS")'),
]


def health():
    b = Board("mail-health", "Mail health, delivery and threats", "now-7d")
    red_if_any = [{"color": "green", "value": None}, {"color": "red", "value": 1}]

    b.row("Status")
    stat(b, "Mail queue", VM, prom(("sum(last_over_time(mailcow_postfix_queue_messages[15m]))", ""), instant=True),
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 20}, {"color": "red", "value": 100}],
         description="Messages waiting in postfix. A growing queue means outgoing mail is stuck.")
    stat(b, "Certificate expires in", VM, prom(("min(last_over_time(mailcow_tls_cert_expiry_timestamp_seconds[1h])) - time()", ""), instant=True),
         unit="s", thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 7 * 86400}, {"color": "green", "value": 21 * 86400}],
         description=f"{HOST_NAME} renews its Let's Encrypt certificate about 30 days before expiry.")
    stat(b, "Containers stopped", VM, prom(("count(last_over_time(mailcow_container_running[15m]) == 0) or vector(0)", ""), instant=True),
         thresholds=red_if_any)
    stat(b, "Blocklistings", VM, prom(("count(last_over_time(mailcow_dnsbl_listed[15m]) == 1) or vector(0)", ""), instant=True),
         thresholds=red_if_any, description="The server's IPs on public spam blocklists (checked hourly via its own resolver).")
    stat(b, "DNS problems", VM, prom(("count(last_over_time(mailcow_dns_check[15m]) == 0) or vector(0)", ""), instant=True),
         thresholds=red_if_any, description="Missing or wrong MX, SPF, DKIM or DMARC records.")
    stat(b, "Reverse DNS wrong", VM, prom(("count(last_over_time(mailcow_ptr_ok[15m]) == 0) or vector(0)", ""), instant=True),
         thresholds=red_if_any, description="Server IPs whose PTR record does not point back to the mail hostname.")

    b.row("Domain DNS (checked hourly)")
    b.add("Records per domain", "table", VM, prom(("last_over_time(mailcow_dns_check[15m])", ""), instant=True, table=True), 14, 14,
          custom=COLORED,
          transformations=[{"id": "groupingToMatrix", "options": {"columnField": "check", "rowField": "domain", "valueField": "status"}},
                           {"id": "organize", "options": {"renameByName": {"domain\\check": "Domain"},
                                                          "indexByName": {"domain\\check": 0, "MX": 1, "SPF": 2, "DKIM": 3, "DMARC": 4, "MTA-STS": 5}}}],
          options={"showHeader": True, "cellHeight": "sm"})
    b.add("What to fix", "table", VM, prom(('last_over_time(mailcow_dns_check{status=~"problem|warning"}[15m])', ""), instant=True, table=True), 10, 14,
          custom=COLORED,
          transformations=[{"id": "organize", "options": {
              "excludeByName": {"Time": True, "Value": True, "__name__": True, "instance": True, "job": True},
              "renameByName": {"domain": "Domain", "check": "Record", "status": "Status", "detail": "Detail"},
              "indexByName": {"domain": 0, "check": 1, "status": 2, "detail": 3}}},
              {"id": "sortBy", "options": {"sort": [{"field": "Status", "desc": True}]}}])

    b.row("Reputation and services")
    b.add("Blocklists", "table", VM, prom(("last_over_time(mailcow_dnsbl_listed[15m])", ""), instant=True, table=True), 8, 9,
          custom={**COLORED, "mappings": [{"type": "value", "options": {
              "1": {"text": "LISTED", "color": "red"}, "0": {"text": "clean", "color": "green"}, "-1": {"text": "lookup failed", "color": "orange"}}}]},
          transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True, "__name__": True},
                                                          "renameByName": {"ip": "Address", "list": "Blocklist", "Value": "Status"}}}])
    b.add(f"Containers ({HOST_NAME} and Insights)", "table", VM,
          prom(("last_over_time(mailcow_container_running[15m])", ""), ("max by (container) (last_over_time(mailcow_container_restarts[15m]))", ""),
               ("time() - max by (container) (last_over_time(mailcow_container_started_timestamp_seconds[15m]))", ""), instant=True, table=True), 8, 9,
          transformations=[{"id": "joinByField", "options": {"byField": "container", "mode": "outer"}},
                           {"id": "organize", "options": {"excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Time 3": True, "__name__": True},
                                                          "renameByName": {"stack": "Stack", "container": "Container", "health": "Health check", "Value #A": "Running",
                                                                           "Value #B": "Restarts", "Value #C": "Up for"},
                                                          "indexByName": {"stack": 0, "container": 1}}},
                           {"id": "sortBy", "options": {"sort": [{"field": "Stack"}]}}],
          overrides=[{"matcher": {"id": "byName", "options": "Up for"}, "properties": [{"id": "unit", "value": "s"}]},
                     {"matcher": {"id": "byName", "options": "Running"}, "properties": [
                         {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "running", "color": "green"}, "0": {"text": "STOPPED", "color": "red"}}}]},
                         {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}])
    b.add("Mail queue over time", "timeseries", VM, prom(("max by (queue) (mailcow_postfix_queue_messages)", "{{queue}}")), 8, 9, custom=STACKED)

    b.row("Delivery quality")
    stat(b, "Delivery rate", VL, log_stat(f"{SMTP_OUT} status:* | stats count() if (status:sent) s, count() if (status:bounced) b "
                                          f"| math 100 * s / (s + b) as v | fields v"), unit="percent",
         thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 90}, {"color": "green", "value": 98}],
         description="Outgoing messages accepted by the receiving server, out of those accepted or bounced.")
    stat(b, "Bounced", VL, log_stat(f"{SMTP_OUT} status:bounced | stats count() v"))
    stat(b, "Messages delayed", VL, log_stat(f"{SMTP_OUT} status:deferred | stats count_uniq(queue_id) v"),
         description="Temporarily refused and retried; each message counts once.")
    stat(b, "Incoming connections encrypted", VL, log_stat(
        'service:postfix program:"postfix/smtpd" ("TLS connection established from" OR "connect from") -disconnect '
        '| stats count() if ("TLS connection established from") t, count() if ("connect from") c | math 100 * t / c as v | fields v'),
        unit="percent", thresholds=[{"color": "orange", "value": None}, {"color": "green", "value": 80}])
    stat(b, "Outgoing with verified certificate", VL, log_stat(
        f'{SMTP_OUT} "TLS connection established to" | extract "]: <trust> TLS connection established to" '
        f'| stats count() if (trust:in(Verified, Trusted)) ok, count() n | math 100 * ok / n as v | fields v'), unit="percent",
        description="Encrypted deliveries where the other server's certificate was checked.")
    stat(b, "Median delivery time", VL, log_stat('service:postfix status:sent | extract "delay=<delay>," | stats quantile(0.5, delay) v'), unit="s")
    b.add("Outgoing results", "timeseries", VL,
          log_range((f"{SMTP_OUT} status:* | stats by (status) count() v", "{{status}}")), 12, 8, custom=BARS)
    bar_top(b, "Encryption of outgoing connections",
            f'{SMTP_OUT} "TLS connection established to" | extract "]: <trust> TLS connection established to" | stats by (trust) count() v | sort by (v) desc', 12, 8,
            description="Verified/Trusted: certificate checked. Untrusted/Anonymous: encrypted only.")
    b.add("Delivery by destination", "table", VL, log_stat(
        f'{SMTP_OUT} status:* to:* | extract_regexp "@(?P<domain>[^@]+)$" from to | stats by (domain) count() if (status:sent) sent, '
        f'count() if (status:bounced) bounced, count_uniq(queue_id) if (status:deferred) deferred | sort by (sent) desc | limit 30'), 12, 10,
          transformations=[{"id": "labelsToFields", "options": {"mode": "columns"}}, {"id": "merge", "options": {}},
                           {"id": "organize", "options": {"excludeByName": {"Time": True, "__name__": True},
                                                          "renameByName": {"domain": "Destination", "sent": "Delivered", "deferred": "Delayed", "bounced": "Bounced"}}}])
    bar_top(b, "Mail received by hour of day (UTC)",
            'service:postfix status:sent "relay=dovecot" | extract_regexp "T(?P<hour>[0-9]{2})" from _time | stats by (hour) count() v | sort by (hour)', 12, 10)

    b.row("Threats")
    for name, f in THREAT_FILTERS:
        stat(b, name.capitalize(), VL, log_stat(f"{SCANNED} {f} | stats count() v"),
             thresholds=[{"color": "green", "value": None}, {"color": "red" if name in ("viruses", "phishing") else "orange", "value": 1}])
    for label, sym in (("SPF passed", "R_SPF_ALLOW"), ("DKIM passed", "R_DKIM_ALLOW")):
        stat(b, label, VL, log_stat(f'{SCANNED} | stats count() if ("{sym}") p, count() n | math 100 * p / n as v | fields v'), unit="percent",
             description="Share of incoming mail where the sender's " + label.split()[0] + " check passed.")
    b.add("Threats over time", "timeseries", VL,
          log_range(*[(f"{SCANNED} {f} | stats count() v", name) for name, f in THREAT_FILTERS]), 12, 8, custom=BARS)
    b.add("Sender authentication results", "timeseries", VL,
          log_range((f"{SCANNED} | stats count() v", "checked"), (f'{SCANNED} "DMARC_POLICY_ALLOW" | stats count() v', "DMARC passed"),
                    (f'{SCANNED} ("DMARC_POLICY_REJECT" OR "DMARC_POLICY_QUARANTINE" OR "DMARC_POLICY_SOFTFAIL") | stats count() v', "DMARC failed")),
          12, 8, custom=LINES)
    bar_top(b, "Where spam comes from (country of sending network)",
            SPAMMY + r' | extract_regexp "ASN\\(0\\.00\\)\\{asn:\\d+, ipnet:[^,]+, country:(?P<cc>[A-Z]{2})" | stats by (cc) count() v | sort by (v) desc | limit 12', 12, 10)
    b.add("Threat senders", "table", VL, log_stat(
        SCANNED + ' (' + " OR ".join(f for _, f in THREAT_FILTERS) + ') | extract_regexp "(?P<threat>VIRUS_FOUND|CLAM_VIRUS|PHISHED_OPENPHISH|PHISHED_PHISHTANK|PHISHING|'
        'DMARC_POLICY_REJECT|DMARC_POLICY_QUARANTINE|BAD_FILE_EXT|ARCHIVE_WITH_EXECUTABLE|MIME_BAD_EXTENSION|MIME_DOUBLE_BAD_EXTENSION|OLETOOLS)" '
        '| stats by (threat, from, action) count() v | sort by (v) desc | limit 30'), 12, 10,
          transformations=table_tx({"threat": "Threat", "from": "Sender", "action": "Action", "Value": "Messages"}, "Messages",
                                   ["threat", "from", "action", "Value"]))
    return b


def account_security(b):
    b.row("Account security")
    tfa = "last_over_time(mailcow_mailbox_tfa[1h])"
    last = "last_over_time(mailcow_mailbox_last_login_timestamp_seconds[1h])"
    stat(b, "Without two-factor login", VM, prom((f"count({tfa} == 0) or vector(0)", ""), instant=True),
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
         description=f"Two-factor login protects the sign-in to {HOST_NAME} and webmail.")
    stat(b, "Inactive for 90 days", VM, prom((f"count({tfa}) - (count((time() - {last}) < 7776000) or vector(0))", ""), instant=True),
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
         description="No sign-in by any protocol for 90 days (or never).")
    stat(b, "App passwords", VM, prom(("sum(last_over_time(mailcow_mailbox_app_passwords[1h]))", ""), instant=True))
    stat(b, "Aliases forwarding outside", VM, prom(("count(last_over_time(mailcow_alias_external_forward[1h])) or vector(0)", ""), instant=True),
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
         description="Aliases that send mail on to addresses on other servers.")
    b.add("Mailbox security", "table", VM,
          prom((tfa, ""), ("last_over_time(mailcow_mailbox_app_passwords[1h])", ""), (f"time() - {last}", ""), instant=True, table=True), 14, 10,
          transformations=[{"id": "joinByField", "options": {"byField": "mailbox", "mode": "outer"}},
                           {"id": "organize", "options": {
                               "excludeByName": {"Time": True, "Time 1": True, "Time 2": True, "Time 3": True, "domain 2": True, "domain 3": True,
                                                 "__name__": True, "__name__ 1": True, "__name__ 2": True},
                               "renameByName": {"mailbox": "Mailbox", "domain 1": "Domain", "Value #A": "Two-factor", "Value #B": "App passwords",
                                                "Value #C": "Last sign-in"}}},
                           {"id": "sortBy", "options": {"sort": [{"field": "Last sign-in", "desc": True}]}}],
          overrides=[{"matcher": {"id": "byName", "options": "Last sign-in"}, "properties": [{"id": "unit", "value": "s"},
                      {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                      {"id": "thresholds", "value": {"mode": "absolute", "steps": [{"color": "text", "value": None}, {"color": "orange", "value": 7776000}]}}]},
                     {"matcher": {"id": "byName", "options": "Two-factor"}, "properties": [
                         {"id": "mappings", "value": [{"type": "value", "options": {"1": {"text": "on", "color": "green"}, "0": {"text": "off", "color": "orange"}}}]},
                         {"id": "custom.cellOptions", "value": {"type": "color-text"}}]}])
    b.add("Aliases forwarding outside this server", "table", VM,
          prom(("last_over_time(mailcow_alias_external_forward[1h])", ""), instant=True, table=True), 10, 10,
          transformations=[{"id": "organize", "options": {"excludeByName": {"Time": True, "Value": True, "__name__": True},
                                                          "renameByName": {"address": "Alias", "domain": "Domain", "target": "Forwards to"}}}])

# ---------------------------------------------------------------- DMARC diagnosis and country names

def mail_hostname():
    for line in open(os.environ.get("MAILCOW_CONF", "/opt/mailcow-dockerized/mailcow.conf")):
        if line.startswith("MAILCOW_HOSTNAME="):
            return line.split("=", 1)[1].strip().lower()
    return ""


HOST = mail_hostname()
HOST_NAME = HOST or "the mail server"     # shown in titles and descriptions
HOST_RX = HOST.replace(".", "\\\\.")
# Later rules override earlier ones, so the most specific come last.
DIAG_RULES = [
    ("", "attention", "Other failure", "Look at the rows in the tables below."),
    ("own_server:no result:fail", "blocked",
     "Mail you did not send, from <as_name>",
     "Receivers applied your DMARC policy (<disposition>). If this network is a service you use (newsletters, CRM, web forms), "
     "add it to the SPF record of <header_from> or set up DKIM there. Otherwise nothing to do."),
    ('own_server:no result:fail spf_domain:~"srs|forwarding"', "no action", "Forwarded and changed on the way",
     "A forwarder changed the message so your DKIM signature broke. Nothing to fix on your side."),
    ("own_server:no result:pass -spf:pass", "no action", "Forwarded by a recipient's mail provider",
     "The forwarding server is not in your SPF, but your DKIM signature survived, so DMARC passed. Nothing to fix."),
    ("own_server:no result:pass spf:pass -dkim:pass", "no action", "<as_name> sends as <header_from> without DKIM",
     "Allowed by SPF so DMARC passes. If you use this service, turn on DKIM signing for <header_from> there."),
    ("own_server:yes -dkim:pass", "needs fixing", "Mail from this server for <header_from> was not signed",
     "If the Health dashboard shows the DKIM key for <header_from> as OK, some messages went out without a signature: "
     "rspamd's own DMARC reports or scripts sending straight to port 25. Send such mail through a mailbox with a login."),
    ("own_server:yes -spf:pass", "needs fixing", "Server address <source_ip> is not in SPF for <spf_domain>",
     "Add ip4:/ip6:<source_ip> to the SPF record of <spf_domain>, or remove that address from the server. "
     "See 'Server addresses SPF does not allow' for the current state."),
    (f'own_server:yes header_from:~"^{HOST_RX}$"', "needs fixing", "Bounce messages sent as MAILER-DAEMON@<header_from>",
     'Publish TXT <header_from> "v=spf1 a -all". Bounces use an empty envelope sender, so receivers check SPF for the '
     "hostname itself; without it they fail DMARC and land in spam. See 'SPF for the server name' for the current state."),
    (f'own_server:no header_from:~"^{HOST_RX}$"', "no action", "Your bounce messages, forwarded by <as_name>",
     "Fixed by the same SPF record for the server name."),
]


def lq(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def diagnosis_query():
    pipes = []
    for cond, action, cause, fix in DIAG_RULES:
        cond_part = f"if ({cond}) " if cond else ""
        pipes += [f"format {cond_part}{lq(action)} as action", f"format {cond_part}{lq(cause)} as cause", f"format {cond_part}{lq(fix)} as fix"]
    return ("service:dmarc -(spf:pass dkim:pass) | " + " | ".join(pipes) +
            " | stats by (action, cause, header_from, fix) sum(n) n | sort by (n) desc | limit 40")


ACTION_MAP = [{"type": "value", "options": {
    "needs fixing": {"text": "needs fixing", "color": "red", "index": 0}, "attention": {"text": "check", "color": "orange", "index": 1},
    "blocked": {"text": "blocked spoofing", "color": "green", "index": 2}, "no action": {"text": "no action", "color": "text", "index": 3}}}]


def dmarc_diagnosis(b):
    b.row("What is causing failures")
    b.add("Causes and fixes", "table", VL, log_stat(diagnosis_query()), 24, 12,
          description="Each failing report row sorted into a cause with what to do. 'No action' rows are normal on the internet. "
                      "Set the time range to the last 7 or 14 days to see only what is still happening; the two panels below "
                      "show the current DNS state.",
          transformations=[{"id": "labelsToFields", "options": {"mode": "columns"}}, {"id": "merge", "options": {}},
                           {"id": "organize", "options": {
                               "excludeByName": {"Time": True, "__name__": True},
                               "renameByName": {"action": "Status", "cause": "Cause", "header_from": "From domain", "n": "Messages",
                                                "fix": "What to do"},
                               "indexByName": {"action": 0, "cause": 1, "header_from": 2, "n": 3, "fix": 4}}}],
          overrides=[{"matcher": {"id": "byName", "options": "Status"}, "properties": [
                          {"id": "mappings", "value": ACTION_MAP}, {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                          {"id": "custom.width", "value": 130}]},
                     {"matcher": {"id": "byName", "options": "What to do"}, "properties": [
                          {"id": "custom.cellOptions", "value": {"type": "auto", "wrapText": True}}, {"id": "custom.inspect", "value": True}]},
                     {"matcher": {"id": "byName", "options": "Cause"}, "properties": [
                          {"id": "custom.cellOptions", "value": {"type": "auto", "wrapText": True}}, {"id": "custom.width", "value": 300}]},
                     {"matcher": {"id": "byName", "options": "Messages"}, "properties": [{"id": "custom.width", "value": 90}]},
],
          options={"showHeader": True, "cellHeight": "lg"})
    b.add("SPF for the server name", "stat", VM, prom(("last_over_time(mailcow_hostname_spf[15m])", "{{detail}}"), instant=True), 8, 6,
          description=f"Bounces are sent as MAILER-DAEMON@{HOST}; receivers check SPF for {HOST} itself.",
          custom={"mappings": [{"type": "value", "options": {"2": {"text": "OK", "color": "green"}, "1": {"text": "incomplete", "color": "orange"},
                                                               "0": {"text": "missing", "color": "red"}}}]},
          options={"reduceOptions": {"calcs": ["lastNotNull"], "values": False, "fields": ""}, "graphMode": "none",
                   "colorMode": "background", "textMode": "value_and_name", "justifyMode": "center"})
    b.add("Server addresses SPF does not allow", "table", VM,
          prom(("last_over_time(mailcow_spf_ip_authorized[15m]) == 0", ""), instant=True, table=True), 16, 6,
          description="This server's public addresses that a domain's SPF record does not cover. Mail leaving from them fails SPF.",
          custom={"noValue": "Every server address is allowed by every SPF record."},
          transformations=[{"id": "groupBy", "options": {"fields": {"ip": {"aggregations": [], "operation": "groupby"},
                                                                    "domain": {"aggregations": ["count"], "operation": "aggregate"}}}},
                           {"id": "organize", "options": {"renameByName": {"ip": "Server address", "domain (count)": "Domains whose SPF misses it"}}}])


COUNTRIES = dict(line.split(" ", 1) for line in """AD Andorra
AE United Arab Emirates
AF Afghanistan
AG Antigua and Barbuda
AI Anguilla
AL Albania
AM Armenia
AO Angola
AQ Antarctica
AR Argentina
AS American Samoa
AT Austria
AU Australia
AW Aruba
AX Åland Islands
AZ Azerbaijan
BA Bosnia and Herzegovina
BB Barbados
BD Bangladesh
BE Belgium
BF Burkina Faso
BG Bulgaria
BH Bahrain
BI Burundi
BJ Benin
BL Saint Barthélemy
BM Bermuda
BN Brunei
BO Bolivia
BQ Caribbean Netherlands
BR Brazil
BS Bahamas
BT Bhutan
BW Botswana
BY Belarus
BZ Belize
CA Canada
CD Congo (DRC)
CF Central African Republic
CG Congo
CH Switzerland
CI Côte d'Ivoire
CK Cook Islands
CL Chile
CM Cameroon
CN China
CO Colombia
CR Costa Rica
CU Cuba
CV Cape Verde
CW Curaçao
CY Cyprus
CZ Czechia
DE Germany
DJ Djibouti
DK Denmark
DM Dominica
DO Dominican Republic
DZ Algeria
EC Ecuador
EE Estonia
EG Egypt
ER Eritrea
ES Spain
ET Ethiopia
EU European Union
FI Finland
FJ Fiji
FM Micronesia
FO Faroe Islands
FR France
GA Gabon
GB United Kingdom
GD Grenada
GE Georgia
GF French Guiana
GG Guernsey
GH Ghana
GI Gibraltar
GL Greenland
GM Gambia
GN Guinea
GP Guadeloupe
GQ Equatorial Guinea
GR Greece
GT Guatemala
GU Guam
GW Guinea-Bissau
GY Guyana
HK Hong Kong
HN Honduras
HR Croatia
HT Haiti
HU Hungary
ID Indonesia
IE Ireland
IL Israel
IM Isle of Man
IN India
IQ Iraq
IR Iran
IS Iceland
IT Italy
JE Jersey
JM Jamaica
JO Jordan
JP Japan
KE Kenya
KG Kyrgyzstan
KH Cambodia
KI Kiribati
KM Comoros
KN Saint Kitts and Nevis
KP North Korea
KR South Korea
KW Kuwait
KY Cayman Islands
KZ Kazakhstan
LA Laos
LB Lebanon
LC Saint Lucia
LI Liechtenstein
LK Sri Lanka
LR Liberia
LS Lesotho
LT Lithuania
LU Luxembourg
LV Latvia
LY Libya
MA Morocco
MC Monaco
MD Moldova
ME Montenegro
MF Saint Martin
MG Madagascar
MH Marshall Islands
MK North Macedonia
ML Mali
MM Myanmar
MN Mongolia
MO Macao
MP Northern Mariana Islands
MQ Martinique
MR Mauritania
MS Montserrat
MT Malta
MU Mauritius
MV Maldives
MW Malawi
MX Mexico
MY Malaysia
MZ Mozambique
NA Namibia
NC New Caledonia
NE Niger
NF Norfolk Island
NG Nigeria
NI Nicaragua
NL Netherlands
NO Norway
NP Nepal
NR Nauru
NU Niue
NZ New Zealand
OM Oman
PA Panama
PE Peru
PF French Polynesia
PG Papua New Guinea
PH Philippines
PK Pakistan
PL Poland
PM Saint Pierre and Miquelon
PR Puerto Rico
PS Palestine
PT Portugal
PW Palau
PY Paraguay
QA Qatar
RE Réunion
RO Romania
RS Serbia
RU Russia
RW Rwanda
SA Saudi Arabia
SB Solomon Islands
SC Seychelles
SD Sudan
SE Sweden
SG Singapore
SI Slovenia
SK Slovakia
SL Sierra Leone
SM San Marino
SN Senegal
SO Somalia
SR Suriname
SS South Sudan
ST São Tomé and Príncipe
SV El Salvador
SX Sint Maarten
SY Syria
SZ Eswatini
TC Turks and Caicos Islands
TD Chad
TG Togo
TH Thailand
TJ Tajikistan
TL Timor-Leste
TM Turkmenistan
TN Tunisia
TO Tonga
TR Türkiye
TT Trinidad and Tobago
TV Tuvalu
TW Taiwan
TZ Tanzania
UA Ukraine
UG Uganda
US United States
UY Uruguay
UZ Uzbekistan
VA Vatican City
VC Saint Vincent and the Grenadines
VE Venezuela
VG British Virgin Islands
VI U.S. Virgin Islands
VN Vietnam
VU Vanuatu
WS Samoa
XK Kosovo
YE Yemen
YT Mayotte
ZA South Africa
ZM Zambia
ZW Zimbabwe""".splitlines())


def flag(code):
    return "".join(chr(127397 + ord(c)) for c in code) if code != "EU" else "🇪🇺"


COUNTRY_MAPPING = [{"type": "value", "options": {
    **{code: {"text": f"{flag(code)} {name}", "index": i} for i, (code, name) in enumerate(sorted(COUNTRIES.items()))},
    "unknown": {"text": "unknown", "index": len(COUNTRIES)}}}]
COUNTRY_FIELDS = {"id": "byRegexp", "options": "^(country|Country|cc)$"}


def name_countries(board):
    """Shows country codes as flag and name in every panel except the world map, whose location lookup needs the codes."""
    for p in board.panels:
        if p["type"] in ("row", "geomap"):
            continue
        overrides = p.setdefault("fieldConfig", {"defaults": {}, "overrides": []}).setdefault("overrides", [])
        overrides.append({"matcher": COUNTRY_FIELDS, "properties": [{"id": "mappings", "value": COUNTRY_MAPPING}]})
    return board

out = sys.argv[1]
for board in map(name_countries, (login_security(), mail_traffic(), mailboxes(), dmarc(), health())):
    with open(f"{out}/{board.uid}.json", "w") as f:
        json.dump(board.render(), f, indent=1)
