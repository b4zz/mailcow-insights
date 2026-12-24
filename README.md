# mailcow-insights

**See what is going on with your mail server, share it with the people it concerns, and let them take care of their own mailbox.**

Insights is an app for [mailcow-dockerized](https://mailcow.email). It keeps the logs and numbers mailcow does not keep, turns them into
graphs and plain advice, and shows everyone the part that is theirs: administrators, domain admins and mailbox users.

![Home for an administrator: what needs attention first, then mail in numbers](docs/images/admin-home.webp)

## Why it exists

mailcow runs a mail server very well, but it does not remember much about it. It shows the latest log lines and how things are right now. It
has no history to look back on and no graphs to give an overview. Has spam gone up? Did that message leave the server? Who keeps trying to sign
in? How fast is this mailbox growing? The answers were spread over the logs of ten containers, or already gone.

So it began with **collecting**: keep the logs and measurements of a running mailcow, and plot them.

Then came **sharing**. Most of what the graphs showed mattered to somebody else: a domain admin whose DKIM record is broken, or a user whose
mailbox is nearly full. They should not need the administrator, or access to the whole server, to see it.

And from there, **doing something about it**. A full mailbox used to end in a request for more quota. But most of what fills one is old
newsletters, notifications and forgotten attachments. Mail on iPhone and Mac shows how much clearer an inbox gets when mail is sorted by what it
is. Insights brings that idea to cleaning up: it sorts the whole mailbox by kind of mail and by sender, so that its owner can make room in a few
clicks.

## The problems it solves

| The problem | What Insights does |
|---|---|
| Logs are short-lived and spread over many containers | Collects them in one place and keeps them for as long as you choose, searchable |
| No history, no overview | Graphs of mail, spam, sign-ins, storage and server load, from the last 24 hours to a year |
| Only the administrator can look | Everyone signs in with their mailcow login and sees their own part, nothing else |
| Numbers do not say what to do | Home lists what needs attention, most serious first, with a button to the place that fixes it |
| "My mailbox is full, can I have more space?" | Clean up shows what fills it and moves old mail to Trash, once or regularly |
| Genuine mail gets stuck in quarantine | The messages worth a look come first, with a safe preview |
| Mail from your domains is not trusted | Checks SPF, DKIM and DMARC, explains failures and gives the exact record to set |
| Problems are found too late | Optional emails: quota warnings, reports, and alerts within minutes |

## How it works for each of them

### Mailbox users: take care of it yourself

[![Clean up: mail by category and sender](docs/images/user-clean-browse.webp)](docs/using.md#clean-up)

- **Mail sorted by what it is.** Every message is Primary, Transactions, Updates, Promotions or Social. Insights looks at the message, at the
  sender, and at what kind of business is behind it: a shop's newsletter is a promotion, its order confirmation is not. If it gets
  one wrong, you can move the sender to another category, and that choice stays.
- **Easy housekeeping.** Look by folder, category, year or sender, see what takes up space, and move it to Trash. "Promotions older than a year"
  is often enough.
- **Or let it happen by itself.** Every week or month, after asking you or automatically. Mail from people, receipts and starred mail are
  never part of it.
- **Hard to regret.** Mail goes to Trash, never straight to deletion, and a clean-up can be put back while it is there.
- **Also:** your held spam, who has used your account, and how to protect it better.

### Domain admins: your domains, without asking

[![Domains: DNS checks, problems first](docs/images/admin-domains.webp)](docs/using.md#domains)

- **Mailboxes** that are nearly full, unused, or protected by a password only
- **Domains** with DNS problems, who sends mail in their name, and why some of it fails
- **Spam, mail flow and sign-ins** of their own domains, and nothing of anybody else's

### Administrators: the whole picture

[![Sign-ins: attacks over time](docs/images/admin-attacks.webp)](docs/using.md#sign-ins)

- All of the above for the whole server, and its health: queue, certificate, blocklists, containers and load
- **Alerts** about attacks, accounts that seem taken over, a growing queue and stopped containers
- **Grafana** with detailed dashboards and log search, behind mailcow's administrator login

It works on phones, in light and dark, and in English, Danish and German. **[See every page in depth](docs/using.md)**.

The pictures show mailcow's default theme and made-up data.

## What guides it

- **Next to mailcow, not inside it.** A compose project of its own that uses mailcow's extension points. mailcow's own files and its database are not
  changed, its updates are not affected, and `./uninstall.sh` takes Insights out again.
- **Everyone sees only their own.** The server checks the role on every request, not just in the menu.
- **Your data stays with you.** Logs, statistics and sorting stay on your server. Messages are sorted by headers and subject, never by reading
  their text. What leaves it are lookups: the
  domain names of senders that write to at least two mailboxes, to learn what kind of business they are, and IP addresses of sign-ins, to find
  their country and network. Once a day it asks GitHub whether there is a new mailcow or a new
  Insights.
- **Advice before numbers.** A graph is there when it helps; what to do comes first.
- **The owner decides.** Nobody else can turn on a clean-up of your mailbox. Emails are off until you, or an administrator for all mailboxes, turn
  them on, and you can always turn yours off.

## Quick start

You need mailcow in `/opt/mailcow-dockerized`, root access, and about 1.5 GB of free memory.

```sh
git clone https://github.com/b4zz/mailcow-insights.git /opt/mailcow-insights
cd /opt/mailcow-insights
./install.sh          # the first run creates .env and stops
vi .env               # set HOME_COUNTRY
./install.sh
```

Then open `https://<your mailcow hostname>/insights/`, or choose **Insights** in mailcow's Apps menu. Collecting starts now, so the graphs
fill up from here on.

## Documentation

| | |
|---|---|
| [Using Insights](docs/using.md) | every page and email in depth, with pictures |
| [Installing and maintaining](docs/install.md) | requirements, settings, updates, what changes in mailcow, troubleshooting |
| [How it works](docs/how-it-works.md) | containers, timers, sign-in, security, how mail is sorted, development |

## License

MIT, see [LICENSE](LICENSE).
