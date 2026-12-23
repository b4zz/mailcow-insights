# How it works

[Overview](../README.md) · [Using Insights](using.md) · [Installing and maintaining](install.md) · **How it works**

- [Overview](#overview)
- [Containers](#containers)
- [Timers on the host](#timers-on-the-host)
- [Sign-in](#sign-in)
- [Links that work without signing in](#links-that-work-without-signing-in)
- [Security and privacy](#security-and-privacy)
- [How mail is sorted](#how-mail-is-sorted)
- [Sender types](#sender-types)
- [Clean-ups](#clean-ups)
- [Quarantine actions](#quarantine-actions)
- [Emails and alerts](#emails-and-alerts)
- [Files](#files)
- [Development](#development)

## Overview

Insights is a compose project of its own next to mailcow. mailcow's `update.sh` never starts, stops or rebuilds anything here.

```mermaid
flowchart LR
  B[Browser] --> N["mailcow's nginx"]
  N -- "who is this?" --> P["mailcow's PHP"]
  N -- socket --> A[Insights app]
  N -- "socket, administrators" --> G[Grafana]
  L["mailcow's logs"] --> V[Vector] --> VL[(VictoriaLogs)]
  H[Host timers] --> VM[(VictoriaMetrics)]
  H --> F[("data and state")]
  VL --> A
  VM --> A
  F --> A
  VL --> G
  VM --> G
  F --> E[Notifier] -- email --> M[Postfix]
```

- **Logs** of mailcow's containers go through Vector into VictoriaLogs.
- **Metrics** and exports from mailcow's database are collected by scripts on the host, so no container has a database password.
- **The app** reads all of this and makes the pages. It changes nothing itself: requests to move mail or release a message are files that
  a script on the host picks up, checks again and carries out.

## Containers

| Container | Job |
|---|---|
| mailcow-insights-app | the web app, on `run/insights.sock` only (uid 101, read-only) |
| mailcow-insights-notifier | sends the optional emails through postfix on 127.0.0.1:25 (uid 101, no listener) |
| mailcow-insights-bans | copies mailcow's fail2ban state from redis to `state/bans/bans.json` (uid 102) |
| mailcow-insights-victorialogs / -victoriametrics | storage, loopback only and with a password, 400 days |
| mailcow-insights-vector | ships mailcow container logs to VictoriaLogs |
| mailcow-insights-docker-relay | the only one with Docker's socket: lets Vector list containers and read logs, nothing else (no network) |
| mailcow-insights-rspamd-metrics | passes on rspamd's figures, and nothing else of rspamd |
| mailcow-insights-node-exporter | metrics of the host |
| mailcow-insights-grafana | dashboards at `/insights/grafana/`, on `run/grafana/grafana.sock` only. `install.sh` adds the plugin for VictoriaLogs, in a fixed version |

## Timers on the host

| Unit | Runs | Job |
|---|---|---|
| `mailcow-insights-export` | every minute | mailboxes, admins and quarantine, for the app and the emails |
| `mailcow-insights-collector` | every 5 minutes | usage and sign-ins |
| `mailcow-insights-health` | every 5 minutes, DNS and blocklists hourly, versions daily | certificate, queue, containers, DNS, blocklists, new versions |
| `mailcow-insights-mailbox` | every 30 minutes | overview of every mailbox for Clean up |
| `mailcow-insights-dmarc` | hourly | reads DMARC reports |
| `mailcow-insights-senders` | nightly | sender types |
| `mailcow-insights-qactions`, `-mactions` | on request | quarantine actions and clean-ups asked for in the app |

The mailbox overview takes folder sizes, dates and flags from Dovecot, and reads the headers of new messages only. The first run reads all of
them, at idle priority. Later runs only look at folders that changed.

## Sign-in

nginx asks `/insights/auth.php` in mailcow's PHP about every request (`auth_request`). It uses mailcow's own session code and answers with the
user, role and domains. With mailcow's "log in as" it refuses, so an administrator cannot open Insights as somebody else. nginx adds a shared key and passes the request to the app's socket.

`MENU` in `app/server.py` says which pages and tabs a role has. The browser draws its menu from that list, and the server refuses every page
that is not on it. Mailboxes and domains are checked against the role in the same way.

Grafana works likewise: nginx lets mailcow administrators through and names them to Grafana, which gives them its Editor role. They can
use dashboards and search logs, but not change users, data sources or settings.

## Links that work without signing in

| Link | Opens | Works |
|---|---|---|
| `/insights/q/<token>/`, in quarantine emails to a mailbox | the held mail of that mailbox, nothing else | 30 days |
| `/insights/q/cleanup/<token>`, in cleanup emails | one clean-up, in numbers only. Mail moves when the button there is pressed | once, until the next email or a change of the choice |
| language links below an email | the same email in another language | 30 days |

The links are signed. Whether the mailbox still exists is looked up again on every request, and nginx does not log these addresses. In emails to
administrators and domain admins, the links to held mail ask them to sign in, because they see the mail of many people. Deleting `link:secret` from the
`state` table in `data/insights/insights.db` makes every link sent so far invalid.

## Security and privacy

- The app has no database password and no network port: it answers on a Unix socket that only mailcow's nginx reaches.
- Every container is read-only except for its own data, cannot gain rights, and has no capabilities. One has a single capability:
  `rspamd-metrics`, to open rspamd's socket. The app, the notifier, the fail2ban copier, Grafana and node-exporter do not run as root in their
  container either.
- VictoriaLogs and VictoriaMetrics listen on loopback only and ask for the password in `secrets/store_key`, so other users of the server cannot
  read the logs. Grafana answers on a socket only.
- Only `docker-relay` has Docker's socket. It passes on a short list of questions that change nothing, and leaves out the environment of
  containers, where passwords are.
- The scripts on the host run as root, because they read mailcow's database and mail through `docker exec`. systemd limits what they can
  write to `data/` and `state/`, and takes away most other rights. Whoever can use Docker is as good as root, though, so that is a second
  line and not a wall.
- Those scripts treat the folders of the app as hostile: they follow no links there and check every request again (`collector/safe_files.py`).
- The mailbox cache in `data/mailbox-cache` can be read by root only. It holds folder, size, date, flags, sender, subject and list headers, never
  the text of messages. The app gets a summary of the user's own mailbox.
- The server never opens links from mail. Unsubscribe pages open in the user's browser.
- Previews of held mail are plain text, never HTML.
- Looking up sender types sends nothing but domain names, of domains that send to at least two mailboxes.
- The country and network of a sign-in come from public DNS zones (rspamd's and Team Cymru's), which see the IP address but not the account.
- Turn on two-factor login for mailcow's administrators, as that login also opens the logs.

## How mail is sorted

`collector/mailbox_scan.py` puts every message in a category, from its headers and subject alone. In short:

1. **What the user chose** for a sender always wins.
2. **The message itself:** social networks, orders and receipts, unsubscribe links and list headers, automatic senders such as `no-reply@`.
   Everything else is primary.
3. **The [sender type](#sender-types)** refines that. A shop's automatic mail is a promotion unless it is about an order; a bank's is an update
   unless it is an offer.
4. **All mail of the address together** catches what a single message does not show:
   - An address that mostly advertises, measured by unsubscribe links and offers in the subjects, has its other newsletters counted as
     promotions too. This finds newsletters without an unsubscribe header. Companies of unknown kind need more offers than known shops.
   - An address that only repeats the same few notices ("You have a new message") sends updates.
   - Someone who answers mail is a person, and stays in primary.
   - Orders, returns, complaints and mail meant for one person, such as a confirmation of an address, are kept out of promotions.

When the rules change, `CLASSIFIER` in that file is raised, and every mailbox is sorted again at the next overview. Sorting never moves mail.

## Sender types

`sender_types.py` keeps `data/insights/senders.json`: what kind of business each sending domain is. New domains, and known ones after some months, are
looked up by `sender_lookup.py` on their own homepage and "About us" page (robots.txt is respected), on Wikidata, and in the opening of the
English Wikipedia article about them, about one question a second. It runs as `nobody` and connects to public addresses only.

Each finding gives points to one or more types. A type counts as sure with enough points and a clear lead. Corrections made in the app are in
`senders-chosen.json` and always win. `sender_types.py --no-lookups` works everything out again without looking anything up.

## Clean-ups

- Requests go from the app to `data/insights/mactions`, answers to `mresults`. A user can only reach their own mailbox.
- Moves (`doveadm move`, which does not train the spam filter) and emptying (`doveadm expunge`) are queued in `data/mailbox-jobs`, one file per
  mailbox, which only root can read or change. The app gets a copy in `data/insights/mjobs` for the log on the page, kept for 30 days.
- Each mailbox has one running at a time, up to three mailboxes side by side. After a restart the queue carries on.
- One that fails is tried again after 1, 5, 15 and 60 minutes, in smaller portions, before it is marked as failed.

Regular cleanup (`app/cleanup.py`) uses the same queue. With **Ask me first**, ages count from when the email was sent, and it stops when there is
more than the email said. An automatic run stops and asks when far more is due than can have become old enough since the last one.

## Quarantine actions

Requests go through `data/insights/qactions` and `qresults`, up to 25 messages at a time, and the user's rights are checked again on the host.
Release and Delete use mailcow's own quick links. Learn as spam teaches rspamd the way mailcow does, then deletes.

## Emails and alerts

The notifier sends through mailcow's Postfix. The sender must be an address in a local domain, so that the mail is signed and passes DMARC.
Settings, what was sent and a delivery log are in `data/insights/insights.db`.

- Reports start with the same list as Home. Both come from `attention()` in `app/server.py` and the rules in `app/advice.py`.
- Reminders about account safety are emailed once a month at most.
- Alerts (`app/alerts.py`) are checked every 2 minutes and compared with the recent history of the mailbox or server. A sign-in attack, for
  example, must be at least 4 times the normal rate and at least 400 failures in 15 minutes on the whole server.
- New versions (`collector/versions.py`): the installed mailcow is read at every health check, GitHub's list of mailcow's releases and the version tags
  (`26.12.1`) in Insights' own git repository once a day, after 4:00 server time. After a failure it asks again an hour later, and the page says
  "No data" when there was no answer for some days. A release counts as a security update when its title or notes mention security or a CVE, and
  so do versions in between that were skipped. The title of a revision (`2026-12a`) counts only where it differs from the month's. Nightly builds cannot be compared. Nothing is updated from here.
- Domains of spam senders are written with a middle dot (`example·com`) in emails. Otherwise rspamd finds them on blocklists and treats the
  notification itself as spam.

## Files

```
compose.yml            all containers (project name mailcow-insights)
.env                   settings (see .env.example)
app/                   Insights: server.py (web app), advice.py (suggestions), notify.py (emails), cleanup.py (regular cleanup),
                       notifier.py, i18n.py + lang/ (languages), static/ (app.js: menu, pages, tables, charts; ui.js + preview.js:
                       shared parts; storage.js: Clean up; qmanager.js: held mail; senders.js: Sender types; page.css: layout)
bans/bans.py           fail2ban sidecar (the only holder of the redis password)
relay/relay.py         what Vector may ask Docker, and what may be read from rspamd
collector/             host scripts + systemd units: mail_stats, directory_export, health_checks, dmarc_reports,
                       mailbox_scan + mailbox_actions (Clean up), quarantine_actions, sender_types +
                       sender_lookup (Sender types); safe_files (files shared with the app), stores (logs and metrics), versions
grafana/ vector/ victoriametrics/   stack configuration; grafana/build_dashboards.py writes grafana/dashboards (install.sh)
mailcow/               auth.php (php-fpm auth check), site.insights.custom (nginx include template), override.py (compose override)
tests/                 the tests, see Development
docs/                  this documentation
secrets/               insights_key (nginx <-> app), redis_pass (bans sidecar only), store_key (logs and metrics)
state/                 bans/bans.json; mailcow/ = directory.json, quarantine.json, versions.json (readable by uid 101 only)
data/                  victorialogs, victoriametrics, grafana, vector, collector state, insights (settings DB)
run/                   Unix sockets (app, Grafana), mounted into mailcow's nginx
```

## Development

- After editing `app/*.py`: `docker compose restart app notifier`. Static files are picked up directly.
- After editing `mailcow/auth.php`: restart mailcow's php-fpm, as its opcache never checks files again.
- Tests: `for t in tests/test_*.py; do python3 $t || break; done` and `sh tests/update.sh`. They need neither a mail server nor Docker.
  `tests/install/run.sh` installs Insights for real next to a stand-in for mailcow, on a machine to throw away.
- GitHub runs the tests for every change on `main` and every pull request, together with Gitleaks (secrets), Semgrep (PHP, Python, JavaScript) and
  Bandit (Python). CodeQL starts when the repository is public. All of it is in `.github/`.
- Versions are `YY.MM.number`: the last two digits of the year, the month, and a number that starts at 1 every month. A new version is a tag:
  `git tag 26.12.1 && git push origin 26.12.1`. `update.sh` and the notice about new versions go by the highest one, not by what is on
  `main`.
- Links to pages of earlier versions, also in old emails, are translated by `fromOld` in `app/static/app.js`.

### Languages

English is the language of the code: `tr("Show {n} more", ...)` looks the text up and falls back to English.

- `app/lang/<lang>.json`: texts of the server and the emails; `app/static/lang-<lang>.json`: texts of the browser
- `app/lang/phrases.json`: texts that the host scripts write, which are translated when shown
- `python3 app/lang/check.py` lists missing, unused and mismatched translations; run it before a release

A new language needs these two files and a line in `LANGS` in `app/i18n.py`, and a flag in `app/static/app.js`.

### Pictures in this documentation

They show made-up data in mailcow's default theme. Never use pictures of a real server: they contain addresses, senders and subjects.
