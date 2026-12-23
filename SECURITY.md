# Security

Insights reads mailcow's logs, the headers of mail and held messages, and it can move mail. The part that people reach is therefore kept apart
from the part that can do these things.

## The parts

| | Runs as | Can reach |
|---|---|---|
| **App** | uid 101, read-only container without capabilities | A socket that only mailcow's nginx opens, the logs and metrics, its own folder. No database password, no mail, no Docker. |
| **Sign-in check** (`mailcow/auth.php`) | mailcow's php-fpm | mailcow's session and database. |
| **Scripts on the host** (`collector/`) | root, limited by systemd | mailcow's database and mail, through Docker. Can write to `data/` and `state/` only. They open no port. |
| **docker-relay** | root in a container without network | Docker's socket. Answers a short list of questions for Vector and changes nothing. |

## The rules it enforces

- mailcow's session is checked again on every request. Role, mailbox and domains decide what the server answers, not what the menu shows.
- Users reach their own mailbox only, domain admins their own domains.
- mailcow's "log in as" is refused, so nobody can clean up somebody else's mailbox.
- The app only asks for a change. A script on the host checks the request and the rights of the user again before it does anything.
- Those scripts follow no links in folders that the app can write to, and the queue of clean-ups can be changed by root only.
- Requests that change something need a header and a content type that other sites cannot send.
- Text from mail is only shown as text. The content security policy forbids inline and foreign code.
- Links in emails that work without signing in are signed, end after 30 days, and open the held mail of one mailbox. Administrators sign in.
- Attachments that anybody can send, such as DMARC reports, are limited in size and cannot refer to other files.

## What you have to trust

- **Root on the server, and whoever can use Docker there**, can read everything, with or without Insights.
- **mailcow's php-fpm and nginx.** Someone who takes over mailcow's web application can act as anyone in Insights too.
- **The emails.** Whoever reads a quarantine summary of a mailbox can use its links. Deleting `link:secret` from the `state` table in
  `data/insights/insights.db` ends all of them.
- **`data/`** holds logs with addresses, and senders and subjects of mail, not encrypted. Protect copies of it like the mail itself.
- **`update.sh`** runs what is in this repository as root. It goes to released versions only, and only when you start it.

## Report a problem

Please report security problems privately, with "Report a vulnerability" on the repository's Security tab, not in a public issue.
