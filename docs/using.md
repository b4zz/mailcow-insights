# Using Insights

[Overview](../README.md) · **Using Insights** · [Installing and maintaining](install.md) · [How it works](how-it-works.md)

- [Finding your way](#finding-your-way)
- [Home](#home)
- [Clean up](#clean-up) (mailbox users)
- [Spam](#spam)
- [Account](#account) (mailbox users)
- [Mailboxes](#mailboxes) (admins)
- [Domains](#domains) (admins)
- [Mail flow](#mail-flow) (admins)
- [Sign-ins](#sign-ins) (admins)
- [Server](#server) (administrators)
- [Sender types](#sender-types) (administrators)
- [Emails](#emails)
- [Settings](#settings) (administrators)
- [Grafana](#grafana) (administrators)

"Admins" means administrators and domain admins. Domain admins see their own domains only.

## Finding your way

The menu depends on who signs in:

| Role | Menu |
|---|---|
| Mailbox user | Home, Clean up, Spam, Account, Emails |
| Domain admin | Home, Spam, Mailboxes, Domains, Mail flow, Sign-ins, Emails |
| Administrator | Home, Spam, Mailboxes, Domains, Mail flow, Sign-ins, Server, Sender types, Settings |

- **Period and domain:** pages with statistics have a period at the top, from 24 hours to a year. Admins can also narrow most
  pages down to one domain.
- **Find mailbox or domain** (admins), or the `/` key, jumps to a mailbox, a domain or a page. It does not search mail.
- **Language** (English, Danish, German) and **light or dark** are at the bottom of the menu. The language is kept per account and also
  counts for the emails.

![Find, with matching domains and mailboxes](images/admin-find.webp)

On a phone the menu is a bar at the bottom, with further pages under **More**. Lists show what matters most; tap a row for the rest.

<p>
<img src="images/phone-home.webp" width="250" alt="Home on a phone">
<img src="images/phone-clean.webp" width="250" alt="Clean up on a phone">
<img src="images/phone-mailboxes.webp" width="250" alt="Mailboxes on a phone">
</p>

The dark version follows mailcow's own switch:

![Home in dark mode](images/dark-home.webp)

## Home

Home answers one question: is there something I should do? The most serious comes first, and each item has a button that leads to
the place that fixes it. What was checked and is fine is summed up in one line below.

![Home for a mailbox user](images/user-home.webp)

- **Mailbox users** see how full the mailbox is and how much can be freed, held messages worth a look, clean-ups that wait for them,
  and steps to a safer account.
- **Admins** see full mailboxes, missing or wrong DNS records, mail that fails DMARC, and accounts with only a password.
  Administrators also see the mail queue, certificate, services, disk and blocklists.

**In numbers** below shows mail received and sent, spam caught and failed sign-ins. Click a number for its chart.

## Clean up

For mailbox users. The top shows how full the mailbox is and what fills it. Below are four tabs.

> Moving mail to Trash frees no space until Trash is emptied. Until then, everything can be put back.
> Emptying Trash or Junk deletes the messages for good, and always asks first.

### Suggestions

The quickest ways to make room: old promotions, social mail and updates, very large messages, newsletters that are rarely opened,
Trash and Junk, and extra folders made by mail apps. **Show them** opens the messages under Browse; **Move to Trash** asks first.

![Suggestions for making room](images/user-clean-suggestions.webp)

### Browse

Explore everything in the mailbox, and move what you choose to Trash.

![Browse: the Promotions category with its senders](images/user-clean-browse.webp)

1. **Choose where to look** on the left: **Folders**, **Categories** or **Years**. Choices can be combined with each other and with an
   age, for example "Archive, promotions, 2014 and earlier".
2. **See what matches** on the right, as **Senders** (how much, how much is unread, the latest subject) or as the
   **Largest messages**.
3. **Move to Trash** one sender, ticked messages or everything that matches. Mail from people, receipts and sent mail stay unless you
   choose to include them.

Also here:

- **Unsubscribe** opens the sender's own unsubscribe page in your browser.
- **Category** puts a sender in another category for good. Your choice always wins over the automatic sorting.
- **Merge** moves the contents of extra folders such as "Deleted Messages" or "Sent Items" into the standard ones.

The categories:

| Category | Contains |
|---|---|
| Primary | mail from people, and everything that fits nowhere else |
| Transactions | orders, receipts, invoices, bookings and deliveries |
| Updates | notifications, alerts, security notices, mailing lists and news |
| Promotions | offers and marketing |
| Social | notifications from social networks |

mailcow has no categories of its own. Insights works them out, see [How mail is sorted](how-it-works.md#how-mail-is-sorted).

### Automatic

Regular cleanup moves old promotions, social mail and, if you choose so, updates to Trash every week (Sunday) or month (the 1st).
It is off until the owner of the mailbox turns it on.

![Regular cleanup, set to ask first](images/user-clean-automatic.webp)

| Choice | What happens |
|---|---|
| **Off** | You clean up yourself. |
| **Ask me first** | An email shows what can go. Nothing moves until you press the button in it or on this page, and only what the email listed can go. |
| **Automatic** | It happens by itself. An email always tells what was moved. No email when nothing was. |

**Always kept:** primary mail, receipts, sent mail, starred and answered messages, senders you chose to keep, and anything you put
back before. **Go through the senders** lists everyone whose mail would go, by company, so you can choose whom to keep.

If an automatic run finds far more than expected, for example because mail is sorted differently than last time, it moves nothing
and asks you.

### Log

Clean-ups run on the server, so you can leave the page. The log keeps them for 30 days.

![The cleanup log, with a clean-up that waits for an answer](images/user-clean-log.webp)

- **Put back** returns the messages to the folders they came from while they are still in Trash. **Choose senders** puts back some only.
- One that waits can be cancelled. One that fails is tried again by itself, up to an hour apart, and can be tried at once.

## Spam

### Held

mailcow's quarantine, with the messages that may be genuine first.

![Held messages with a preview](images/admin-spam-held.webp)

A message is **worth a look** when it has no virus, phishing or faked sender, and one of these is true: the mailbox has had
mail from the sender before, the sender's domain is verified, or the message is just over the limit and not part of a campaign.

- **The score** shows how close the message was to the limits of that mailbox.
- **The preview** is plain text. No pictures are loaded, no links can be clicked and nothing in the message runs.
- **Release to inbox** delivers it, **Delete** removes it, and **Learn as spam** also teaches the filter. Tick several to handle up to 25
  at once.

Mailbox users see their own held mail, admins that of every mailbox they manage.

### The other tabs

| Tab | For | Shows |
|---|---|---|
| Threats | admins | viruses, phishing, spoofed senders and dangerous attachments |
| Spam filter | everyone | what the filter did, why mail was marked, where spam comes from |
| Sender checks | admins | how much incoming mail passes SPF, DKIM and DMARC |
| What was stopped | mailbox users | what was kept away from the mailbox |
| Teach the filter | mailbox users | how to train the filter by moving mail to and from Junk |

![Threats that were stopped](images/admin-threats.webp)

## Account

For mailbox users: steps to a safer account, and who has used it.

![Protection of an account](images/user-account.webp)

- **Protection:** two-factor login, passkey, age of the password, recovery address, app passwords and forwarding. A new password is
  suggested after 3 months, or after a year with two-factor login or a passkey. Insights cannot tell whether a password is strong, as
  mailcow only stores a hash.
- **Your sign-ins:** when and from which countries the account was used.
- **Attempts by others:** failed sign-ins, mostly bots that try common passwords.

## Mailboxes

One row per mailbox: space, messages, protection, last sign-in and held mail. The buttons above filter the list, for example to mailboxes
that are 80% full, have only a password, or have not been used for 90 days.

![All mailboxes](images/admin-mailboxes.webp)

Open a mailbox for its size over time with a forecast, protection, forwarding, sign-ins and held mail:

![One mailbox in detail](images/admin-mailbox.webp)

**Growth** shows how mailboxes and domains fill up over time.

## Domains

One row per domain with its MX, SPF, DKIM, DMARC and MTA-STS records. Problems come first, in words.

![All domains, problems first](images/admin-domains.webp)

Open a domain to see what is wrong and the exact record to set, ready to copy:

![One domain with the records to fix](images/admin-domain.webp)

The other two tabs come from DMARC reports, which other mail servers send about mail in your domains' names. They need
`DMARC_MAILBOX`, see [Settings](install.md#settings).

- **Who sends as you:** every server that sent mail in your names, and whether it passed.
- **Why mail fails:** each failure sorted by cause, with what to do. Forwarded mail and blocked spoofing need nothing.

![Why mail fails, with what to do](images/admin-dmarc-why.webp)

## Mail flow

| Tab | Shows |
|---|---|
| Traffic | mail in and out, top sender domains, busiest mailboxes, when mail arrives |
| Delivery (administrators) | whether outgoing mail arrives, how fast, how it is encrypted, what was delayed or returned |
| Refused | mail the server did not take, and why |

![Mail in and out](images/admin-flow.webp)

## Sign-ins

| Tab | Shows |
|---|---|
| Sign-ins | successful sign-ins, and those from outside your home country |
| Attacks | failed attempts, where they come from and which accounts they aim at |
| Blocked | networks shut out by mailcow's fail2ban, now and before |

![Failed sign-ins over the last 30 days](images/admin-attacks.webp)

## Server

For administrators. **Status** has one line for each thing that must work: mail queue, certificate, blocklists, reverse DNS, domain DNS,
services, and whether mailcow and Insights are up to date. **Services** lists the containers, and **Load** shows processor, memory, disk and network.

![The state of the server](images/admin-server.webp)

## Sender types

For administrators. Insights finds out what kind of business is behind each domain that sends mail to the server, such as a shop, a bank
or a newspaper. That makes the categories under Clean up more precise: a bank's notice is an update, a shop's newsletter is a promotion.

![Sender types and how they were decided](images/admin-sender-types.webp)

- **To review** lists domains that were unclear or not recognised and still send mail.
- Open a domain to see why it has its type and how its mail would be sorted with another one, and to correct it. Your correction
  always wins.
- Only domains that send to at least two mailboxes are looked up, so that no lookup concerns mail only one person gets.

## Emails

All emails are optional. Nothing is sent until someone turns it on, or an administrator sets a default for mailboxes. **Preview** shows an
email with your own data, and **Send test** sends it to you.

![Choosing emails](images/user-emails.webp)

| Email | Mailbox user | Domain admin | Administrator |
|---|---|---|---|
| **Quota warnings** | at 80–95% (your choice), again at 95% and 100%: when it will be full and the quickest ways to make room | any mailbox in their domains | any mailbox |
| **Quarantine summary** | straight away, or every hour, day or week: the messages worth a look, the rest summed up | their domains, with campaigns that hit several mailboxes | the whole server |
| **Mail report** | weekly or monthly: what needs attention, what to clean up, mail in numbers, one tip | what needs attention, growth, mail and spam | also server health |
| **Alerts** | – | within minutes, see below | also about the server |
| **Regular cleanup** | comes with [regular cleanup](#automatic) | – | – |

<img src="images/email-quarantine.webp" width="520" alt="A quarantine summary by email">

The buttons in a mailbox's quarantine summary work without signing in for 30 days, and only for that mailbox's quarantine. Do not forward these
emails. In the summaries of administrators and domain admins the same buttons ask them to sign in.

**Alerts** tell about:

- a password attack far above what is normal, and a password that seems to have been guessed
- a sign-in from a country that is new for the account
- outgoing spam, or an account that suddenly sends a lot
- new forwarding to another server, a new app password, two-factor login turned off
- DNS records that worked and now fail
- for administrators also: a growing mail queue, a stopped mailcow container, the server on a blocklist, and a new version of mailcow

Each is sent once. Problems that last, such as a full queue, get a "back to normal" email when they are over. A new version of mailcow is told
about in the morning. A security update is sent as soon as Insights finds it, also to those who only want the most serious alerts.

## Settings

For administrators. **My emails** are your own. **Emails for everyone** has the sender, time zone, hour and default language, which roles may
use which email, and the defaults for mailboxes. Regular cleanup can be taken away here, but only the owner of a mailbox can turn it on.

![Settings for everyone](images/admin-settings.webp)

## Grafana

Administrators get **Open Grafana** and **More detail in Grafana** on the pages that have a matching dashboard: mail traffic, DMARC, login
security, mailboxes and mail health. It opens for the same period, without another password. You can also search the logs there and make
dashboards of your own.

It is open to mailcow administrators only. As that login also opens the logs of all mail, turn on two-factor login for it.
