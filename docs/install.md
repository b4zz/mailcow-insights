# Installing and maintaining

[Overview](../README.md) · [Using Insights](using.md) · **Installing and maintaining** · [How it works](how-it-works.md)

- [Requirements](#requirements)
- [Install](#install)
- [Settings](#settings)
- [Update](#update)
- [What it changes in mailcow](#what-it-changes-in-mailcow)
- [Uninstall](#uninstall)
- [Troubleshooting](#troubleshooting)

## Requirements

- mailcow-dockerized in `/opt/mailcow-dockerized` with the default `COMPOSE_PROJECT_NAME=mailcowdockerized`
- Linux with systemd, Docker with the compose plugin, `python3` and `curl` (developed on Debian 13 with Python 3.13)
- Root access on the mail server
- Internet access while installing and updating, for the container images and Grafana's plugin for VictoriaLogs (from grafana.com)
- About 1.5 GB of free memory (the limits of all containers add up to about 3 GB) and a few GB of disk. [You choose](#how-long-logs-are-kept) how
  long logs are kept and how much space they may take

## Install

```sh
git clone https://github.com/b4zz/mailcow-insights.git /opt/mailcow-insights
cd /opt/mailcow-insights
./install.sh          # first run: creates .env with a random Grafana password, and stops
vi .env               # set HOME_COUNTRY, optionally DMARC_MAILBOX
./install.sh
```

It must live in `/opt/mailcow-insights`. The first install recreates mailcow's web server and PHP containers, so webmail and the mailcow
pages are away for a moment. Mail is not affected.

Open `https://<your mailcow hostname>/insights/`, or choose **Insights** in mailcow's Apps menu. Statistics fill up from the moment of
installation. Clean up appears once the mailboxes have been read for the first time, which starts within about 15 minutes and takes
roughly 15 minutes for a mailbox of 200,000 messages.

## Settings

Settings in `.env` need `./install.sh` afterwards:

| Setting | |
|---|---|
| `HOME_COUNTRY` | Required. Two-letter code of the country your users normally sign in from. Sign-ins from elsewhere are shown as "from abroad". |
| `KEEP_DAYS` | How many days of logs and measurements to keep, 400 if you change nothing. See [below](#how-long-logs-are-kept). |
| `KEEP_LOGS_GB` | The most disk space the logs may take, in GB. 10 if you change nothing. |
| `DMARC_MAILBOX` | Optional. The mailbox that gets your domains' DMARC reports (`rua=`). Fills **Who sends as you** and **Why mail fails** under Domains. |
| `DMARC_OWN_IPS` | Optional. Extra addresses that count as this server in DMARC reports. |
| `GRAFANA_ADMIN_PASSWORD` | Password of Grafana's built-in `admin`, made by the first `install.sh`. It cannot be used to sign in: Grafana takes mailcow's administrator login. |

`install.sh` adds `MAILCOW_HOSTNAME`, copied from mailcow. Everything about emails is set in the app, under **Settings**.

mailcow's own quota warnings and quarantine notices keep working. If you use those of Insights instead, turn mailcow's off: the
quarantine notification per mailbox (never), and quota warnings with a Dovecot `service quota-warning` override.

With mailcow-themer installed, the pages take the colours of mailcow's theme. Otherwise they look as in the pictures here.

### How long logs are kept

Choose what suits you: a month because of your privacy rules, a year to compare seasons, or several years. Set `KEEP_DAYS` in `.env` to a number of days
from 7 to 3650 and run `./install.sh`.

- **A lower number deletes older logs and measurements for good.** A higher one keeps more from now on, but does not bring anything back.
- **`KEEP_LOGS_GB` goes first.** When the logs reach it, the oldest are deleted, so that they never fill the disk that mail needs. Raise it too if you keep
  logs for years on a busy server. `du -sh data/victorialogs` shows what they take now.
- Graphs over a longer period than you keep show what there is.
- The daily sizes behind the storage graphs, which hold no logs, are always kept for 400 days.

## Update

```sh
cd /opt/mailcow-insights
./update.sh --check   # is there a new version? (exit code 3 if so; works without root)
./update.sh           # update and apply it
```

`update.sh` moves to the newest released version, adds new settings to `.env` with their defaults, pulls newer container images, runs
`install.sh`, and restarts only what changed. `./update.sh --main` takes the newest changes instead, before they are released. It stops if you changed files that belong to the project. `.env`, `secrets/`, `data/` and `state/` stay as they
are. `./update.sh --force` applies everything again even when nothing is new.

mailcow's `update.sh` does not update Insights, and the other way round.

## What it changes in mailcow

| Where | What |
|---|---|
| `data/conf/nginx/site.insights.custom` | the address `/insights/`, and an Insights button in SOGo's top bar (on a phone: in SOGo's side menu). mailcow's `custom-sogo.js` is served unchanged with a short script after it |
| `data/web/inc/vars.local.inc.php` | the entry in the Apps menu, in a marked block |
| `docker-compose.override.yml` | two bind mounts, for PHP and nginx. Lines of other add-ons are left alone, and the previous file is kept in `data/override.previous` |
| the host | systemd units named `mailcow-insights-*` |

mailcow ignores these files in git, so its updates leave them alone. Nothing in mailcow's database or configuration is changed.

## Uninstall

```sh
/opt/mailcow-insights/uninstall.sh
```

This removes all of the above and the containers. The directory with the collected data stays; delete it yourself if you want to.

## Troubleshooting

| Problem | Look at |
|---|---|
| Emails are not sent | `docker logs mailcow-insights-notifier`, and the list of sent emails under Emails |
| Grafana's log panels say the plugin is not found | run `./install.sh` again: it could not download the plugin |
| Pages without data | `docker logs mailcow-insights-app`, `docker logs mailcow-insights-vector` |
| Mailbox sizes or sign-in dates are old | `journalctl -u mailcow-insights-collector` |
| Clean up is missing or old | `journalctl -u mailcow-insights-mailbox` |
| A clean-up fails | the Log tab, `journalctl -u mailcow-insights-mactions` |
| No DMARC reports | `journalctl -u mailcow-insights-dmarc`, and `DMARC_MAILBOX` in `.env` |
| Are the timers running? | `systemctl list-timers 'mailcow-insights-*'` |

`./install.sh` can be run again at any time and repairs what is missing.
