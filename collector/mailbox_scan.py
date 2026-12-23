#!/usr/bin/env python3
"""Mailbox storage overview for the Clean up page: what takes up each mailbox's quota, and what could go.

For every active mailbox this keeps a small cache of message metadata (folder, size, date, read flag, sender,
subject and the list headers newsletters carry), never message bodies, and writes a summary for the app:
folders, storage by year, the largest messages, newsletter senders with their unsubscribe links, and categories.

Categories are worked out here from headers, the way mail apps sort mail into tabs; mailcow has none of its own:
  social        notifications from social networks
  transactions  orders, receipts, invoices, bookings, deliveries
  promotions    offers and marketing (List-Unsubscribe, bulk mail)
  updates       automatic mail (notifications, alerts, no-reply senders) and news newsletters: senders whose
                subjects mostly list several headlines and rarely mention offers; also mailing lists (discussions and
                announcements such as security notices), told apart from newsletters by their List-Id
A user can put a sender in another category on the Clean up page; that choice beats the rules.
  primary       everything else, mostly mail from people

What kind of business owns the sender's domain (see sender_types.py) refines this: a shop's automatic mail is
promotions unless it is about an order, a bank's is updates unless it is an offer, and so on.

The first run reads the headers of every message (a couple of minutes for a mailbox of 200,000 messages); later
runs read only new mail. The cache (data/mailbox-cache, root only) holds subjects and senders and stays on this
server. Run with a mailbox address to scan just that one.
"""
import email.header
import email.utils
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import safe_files as sf  # noqa: E402
import sender_lookup  # noqa: E402

BASE = "/opt/mailcow-insights"
CACHE = f"{BASE}/data/mailbox-cache"      # host only
OUT = f"{BASE}/data/insights/mailbox"     # summaries, read by the app
JOBS = f"{BASE}/data/mailbox-jobs"        # clean-ups per mailbox, see mailbox_actions; host only
SHOWN = f"{BASE}/data/insights/mjobs"     # a copy of them for the app, never read back
JOB_DAYS = 30                              # how long finished ones stay in the log
SENDERS_FILE = f"{BASE}/data/insights/senders.json"           # what kind of business each sender's domain is, see sender_types
SENDERS_CHOSEN = f"{BASE}/data/insights/senders-chosen.json"  # corrected by an administrator in the app
DIRECTORY = f"{BASE}/state/mailcow/directory.json"
DOVECOT = "mailcowdockerized-dovecot-mailcow-1"
APP_UID = 101
CHUNK = 4000
HEADERS = ("from", "subject", "list-id", "list-unsubscribe", "list-unsubscribe-post", "list-post", "precedence",
           "auto-submitted", "x-mailer", "feedback-id")
LARGE = 200
FOLDER_SENDERS = 60    # per category when the page is narrowed down
BIG = 1024 ** 2        # what counts as a large message there
SENDERS = 120          # per category, by number of messages
SENDERS_LARGE = 30     # and by size
AGES = (30, 90, 180, 365, 730, 1095, 1825)   # days: the ages mail can be cleaned up by
# Addresses at these say nothing about who sends: everyone has one, or many companies send through them.
SHARED = set("""gmail.com googlemail.com outlook.com hotmail.com live.com msn.com yahoo.com ymail.com icloud.com me.com mac.com aol.com gmx.net gmx.de
    web.de proton.me protonmail.com mail.com mail.ru yandex.ru qq.com 163.com mailchimpapp.net mcsv.net rsgsv.net sendgrid.net mandrillapp.com amazonses.com
    mailgun.org substack.com mlsend.com cmail19.com cmail20.com createsend.com sendinblue.com hubspotemail.net klaviyomail.com""".split())
SECOND = {"co", "com", "org", "net", "gov", "ac", "edu", "or", "ne", "go"}     # co.uk, com.au


def company(addr):
    """Who a sender is, whatever address or subdomain it uses: "domain:shop.example", or "from:" and the address for shared domains."""
    host = (addr or "").lower().rsplit("@", 1)[-1].strip(".").split(".")
    own = ".".join(host[-3:] if len(host) > 2 and len(host[-1]) == 2 and host[-2] in SECOND else host[-2:])
    return f"from:{addr.lower()}" if own in SHARED or len(own) < 4 else f"domain:{own}"


# Who a message counts under: its mailing list, or else its sender's address.
SENDER_KEY = "CASE WHEN list_id != '' THEN 'list:' || list_id ELSE 'from:' || addr END"

# Folder kinds by name (top level, any case); subfolders take their parent's kind.
# Folder names by purpose, in lower case: the names mail apps use in different languages, as in mailcow's own list.
KINDS = {
    "inbox": ("inbox",),
    "sent": ("sent", "sent items", "sent messages", "sent mail", "sent-mail", "sendt", "sendte", "sendt post", "sendt mail",
             "sendte elementer", "sendte mails", "sendte e-mails", "sendte beskeder", "sendte meddelelser", "afsendt", "afsendt post",
             "gesendet", "gesendete objekte", "gesendete elemente", "skickat", "skickade meddelanden", "verzonden", "verzonden items",
             "itens enviados", "enviados", "odoslané", "odoslaná pošta", "odeslaná pošta", "отправленные", "надіслані", "απεσταλμένα"),
    "drafts": ("drafts", "draft", "kladder", "kladde", "mailkladder", "udkast", "utkast", "entwürfe", "concepten", "rascunhos", "koncepty",
               "черновики", "чернетки", "πρόχειρα"),
    "trash": ("trash", "deleted items", "deleted messages", "bin", "rubbish", "papirkurv", "papirkurven", "slettet", "slettede",
              "slettet post", "slettet mail", "slettet mails", "slettede elementer", "slettede mails", "slettede e-mails",
              "slettede beskeder", "slettede meddelelser", "skraldespand", "papierkorb", "gelöschte objekte", "gelöschte elemente", "skräp",
              "borttagna meddelanden", "prullenbak", "verwijderde items", "lixeira", "itens excluídos", "itens excluidos", "koš",
              "odstránené položky", "odstraněná pošta", "корзина", "удаленные", "кошик", "видалені"),
    "junk": ("junk", "junk-e-mail", "junk e-mail", "junk email", "junk mail", "spam", "spam mail", "spammail", "bulk mail",
             "spam misbrug", "uønsket", "uønsket post", "uønsket mail", "uønsket e-mail", "uønskede mails", "uønskede e-mails",
             "uønskede beskeder", "uønskede meddelelser", "ongewenste e-mail", "lixo eletrônico", "nevyžiadaná pošta", "nevyžádaná pošta", "спам",
             "нежелательная почта", "небажана пошта", "ανεπιθύμητα"),
    "archive": ("archive", "archives", "arkiv", "archiv", "arkiveret", "arkiveret post", "arkiveret mail", "arkiveret mails",
                "arkiverede mails", "arkiverede e-mails", "arkiverede elementer", "arkiverede beskeder", "archief", "arquivo", "arquivos", "archív", "архив", "архів"),
}
# The folder the server itself uses for each purpose.
DEFAULTS = {"sent": "Sent", "drafts": "Drafts", "trash": "Trash", "junk": "Junk", "archive": "Archive"}
CONTENT = ("inbox", "archive", "other")   # folders that are sorted into categories

SOCIAL = ("facebookmail.com", "facebook.com", "linkedin.com", "x.com", "twitter.com", "instagram.com", "tiktok.com",
          "pinterest.com", "redditmail.com", "reddit.com", "meetup.com", "nextdoor.com", "strava.com", "snapchat.com",
          "discord.com", "youtube.com", "threads.net", "mastodon.social", "bsky.app", "tumblr.com", "quora.com")
# A receipt needs a whole phrase; single words like "delivery" or "order" are just as common in offers.
TRANSACTION = re.compile(
    r"\b(order confirmation|ordrebekræftelse|orderbekräftelse|your order|din ordre|din bestilling|"
    r"tak for din (ordre|bestilling|betaling|købs?)|thank you for your (order|purchase|payment)|"
    r"receipt|kvittering|invoice|faktura|betalingsbekræftelse|payment (received|confirmation)|"
    r"booking confirmation|bookingbekræftelse|reservationsbekræftelse|your booking|din booking|e-?ticket|boarding pass|"
    r"has (been )?shipped|er (nu )?afsendt|er på vej|track your|pakken er klar|klar til afhentning|ready for pick-?up|"
    r"refund|refusion|kontoudtog|udbetaling)\b", re.I)
TRANSACTION_FROM = re.compile(r"^(orders?|ordre|receipts?|kvittering|invoices?|faktura|billing|payments?|betaling|"
                              r"bookings?|reservations?|shipping|tracking)\b", re.I)
# Offer wording, only used for mail from automatic senders (no-reply and the like), never for mail from people.
PROMO_SUBJECT = re.compile(
    r"(tilbud|rabat|udsalg|"   # also inside Danish compounds: weekendtilbud, åbningstilbud
    r"\b((?<!lån & )(?<!lån og )spar|sale|deals?|black friday|cyber monday|gratis fragt|free shipping|sidste chance|last chance|kun|only|"
    r"gavekort|julegave\w*|forudbestil\w*|pre-?order|kampagne\w*|billig\w*|priser|prisen|lave? pris\w*|"
    r"besparelse\w*|nyheder|new arrivals?|nyhed|på lager|in stock)\b|\d+ ?%)", re.I)
NEWS_DOMAIN = re.compile(r"^(deals?|promo|promotions?|news|newsletters?|nyhedsbrev|nyheder|marketing|offers?|kampagner?|"
                         r"campaigns?|tilbud)\.", re.I)
NEWS_FROM = re.compile(r"^(news|newsletters?|nyhedsbrev|nyhedsmail|marketing|promotions?|promo|offers?|tilbud|kampagner?|"
                       r"deals?|club|magasin|campaign|mailings?|inspiration)\b", re.I)
# A news newsletter lists several stories per subject ("TV test - HDMI 2.2 announced - LG unveils ..."); shops
# rarely do, and the few that do mostly talk offers.
HEADLINES = re.compile(r"\s[-–|•]\s|;\s")
OFFER_SUBJECT = re.compile(
    r"(tilbud|rabat|udsalg|\b(spar|sale|deals?|black friday|cyber monday|gratis fragt|free shipping|sidste chance|"
    r"last chance|gavekort|kampagne\w*|billig\w*|priser|lave? pris\w*|besparelse\w*)\b|\d+ ?%)", re.I)
AUTOMATED_FROM = re.compile(r"^(no[-_]?reply|do[-_]?not[-_]?reply|ikke-?svar|kan-?ikke-?besvares|kanikkebesvares|"
                            r"notifications?|notify|alerts?|system|mailer-daemon|mailer|bounces?|updates?|security|"
                            r"accounts?|postmaster|root|cron|monitor(ing)?)\b", re.I)

SERVICE = {"bank", "insurance", "authority", "utility", "telecom", "health", "education", "nonprofit", "logistics",
           "realestate", "services"}
RECEIPT = re.compile(r"købskvittering|tak for dit .{0,20}køb|thank you for your .{0,25}(?:purchase|order)|e-?kvitto", re.I)
ACCOUNT = re.compile(
    r"adgang fra ny|log ?ind|log ?in|sign.?in|security|sikkerhed|verif|bekræft din|password|adgangskode|adgangsnøgle|"
    r"kodeord|\w*kode\b|\bcode\b|din .{0,20}konto|your .{0,20}account", re.I)
# What happens to an order: belongs with the receipts.
ORDER = re.compile(
    r"\b(?:ordre|order|bestilling|faktura|rma)\w*\W{0,3}(?:nr\.?|number)?\W{0,4}[a-z]?\d{3,}|ordre(?:oprettelse|opdatering)|"
    r"ordre er modtaget|order delivered|leverings(?:bekræftelse|information)|track-?and-?trace|din pakke er|"
    r"click ?& ?collect|refunder|\brefund|handlede (?:hos|på)|opkrævning|føjet penge|added funds|market purchase|"
    r"gift purchase|varer? er (?:færdig|klar)|klar til at sende|nu klar i butikken|payment overview|status på ordre", re.I)
# Answers, appointments and account matters: real notices, whoever sends them.
NOTICE = re.compile(
    r"^\s*\W*(?:re|sv|vs|aw)\s*:|ticket|henvendelse|svar(?:et)? på (?:din|dit)|din sag|sagsnummer|aftale|synstest|"
    r"påmindelse|opsigelse|\bvelkommen|\bwelcome|profil|aktiver|fejl med|error with|besked fra|seller message|"
    r"message waiting|has sent you|you have a reply|customer support|databeskyttelse|privacy|privatliv|fortrolighed|"
    r"\bterms\b|\btos\b|vi ses snart|medlemsår begynder|samtale|chat with|eftersyn|deltagelse|klarmelding|gift copy|"
    r"^\s*\U0001F50A", re.I)
OFFER_EXTRA = re.compile(r"halv pris|\bvind\b|konkurrence|kr\. i gave|\breward\b|kurtagefri|\bgratis\b|\bfree\b|bonus|"
                         r"lower fees", re.I)
# Plainly about one order, whoever sends it: an order with its number, or a named document.
ORDER_MAIL = re.compile(
    r"\b(?:ordre|order|bestilling|bestillings|invoice|faktura|booking|reservation|rma|købs?)(?:s?nummer|s?nr|number|no)?\W{0,3}"
    r"(?:nr\.?|no\.?|number|nummer|authorization)?\W{0,4}[a-z]{0,5}-?(?!(?:19|20)\d\d\b)\d{4,}|"
    r"\b(?:ordre|order|bestillings?|orderbe|forsendelses?|leverings|shipping|shipment|booking|betalings|payment|purchase)[ -]?"
    r"(?:bekræftelse|bekreftelse|kräftelse|confirmation)\b|\bleveringsinformation\b|\byour receipt from\b|"
    r"\b(?:ordren?|order) #?\d+ (?:er |is |has been )?\w*(?:bekræftet|confirm\w+|afsendt|shipped|leveret|delivered)", re.I)
# What follows a purchase, in wordings without an order number: never an offer.
AFTER_SALE = re.compile(
    r"\b(?:ordre|order|bestillings?|købs)-? ?(?:kvittering|bekr\S*|oversigt|opdatering|status|information)|afsendelses ?-?bekr|"
    r"\bretur(?:label|nering|ordre|sag|seddel)|\breturn (?:label|authori[sz]ation)|reklamation|\bgaranti(?:sag|bevis)|"
    r"\b(?:om|angående|vedr\S*|about|regarding) (?:din|your) (?:ordre|order|bestilling|retur)|kundecenter\]|kreditnota|credit note", re.I)
# Meant for this one person, though it may mention an offer or a gift card.
TO_YOU = re.compile(r"\bdu har modtaget|\byou(?: have|'ve) received|opfølgning|follow.?up|\bgodkend din|\btilmeldt|\bconfirm your|\bapprove|\bregistration\b|"
                    r"\bregistrering\b|\bgdpr\b|\bprivacy\b|privatlivs|\bpaket info|\bparcel info", re.I)
NEWSLETTER = re.compile(r"nyhe[dt]s ?(?:brev|mail)|nyhetsbrev|newsletter", re.I)
ANSWER = re.compile(r"^\W*(?:(?:re|sv|vs|aw|fwd?|tr|wg|e)\s*:|\[?fwd?:)|\]\s*re\s*:", re.I)
# An address of a company rather than of a person there.
ROLE_FROM = re.compile(r"^(?:e?shop|web-?shop|store|sales?|salg|ordr?ers?|info|kontakt|contact|kunde\w*|customer\w*|support\w*|service\w*|"
                       r"hello|hej|mail|butik\w*|auto-?mailer|komplett|billing|bookings?|\w*orders)\b", re.I)
# Adverts from banks, insurers, telecoms and the like, whose other mail is mostly notices and articles.
ADVERT = re.compile(
    r"\b0 ?kr\b|"
    r"\bmeet the (?:new|smarter|all-new)|\b(?:smarter|safe|secure|flexible|faster|easier|better) way to\b|\bways? to pay\b|"
    r"\bregister now\b|\bcoming soon\b|\btrading starts\b|\bnew token\b|\bhow to save\b|\bin seconds\b|"
    r"\bovervejer du (?:en )?ny|\bkan du få (?:en )?(?:iphone|samsung|ny)|\bny medlemsfordel|\bnye fordele|"
    r"\bstart (?:en|din) \w*opsparing|\bskift til\b|\bbliv kunde\b|\btil (?:meget )?lavere pris|\bspare? (?:penge|lidt ekstra)", re.I)
MARKETING = re.compile(r"gratis|eksklusiv|exclusive|\bfå en\b|tilfreds|med (?:i )?din (?:ordre|bestilling)|rabat|\bbook (?:din|dine|nu|now)\b", re.I)
MARKETING_HOST = re.compile(r"^(?:em?|me|news|mailing|marketing|promo)\.")
SENDING_HOST = re.compile(r"^(?:e?mails?|em?|im|me|news|nyhedsbrev|newsletters?|nl|info|mailing|marketing|promo)\.", re.I)
NEWSLETTER_HOST = re.compile(r"^(?:nl|newsletters?|nyhedsbrev)\.", re.I)
WEAK = re.compile(r"er på vej|udbetaling|refusion", re.I)     # also ordinary newsletter wording
# iCloud's Hide My Email puts the real sender in the address: hello_at_example_com_<random>_<random>@icloud.com
RELAY = re.compile(r"^(.+)_at_(.+?)_[a-z0-9]{8,}_[a-z0-9]{6,}$")

# List-Ids of newsletter services, which add List-Post like a real mailing list does.
NEWSLETTER_LIST = re.compile(r"\blist-id\b|(^|\.)\d+\.list\.|newsletter|nyhedsbrev", re.I)

CATEGORIES = ("primary", "transactions", "updates", "promotions", "social")
SCHEMA = 2       # cache layout; another value rebuilds the cache
CLASSIFIER = 10  # category rules; another value re-sorts the cached mail without reading it again


def log(msg):
    print(msg, flush=True)


def doveadm(*args, timeout=900):
    out = subprocess.run(["docker", "exec", DOVECOT, "doveadm", *args], capture_output=True, timeout=timeout)
    if out.returncode not in (0, 2):   # 2: some messages were expunged while fetching
        raise RuntimeError(f"doveadm {args[0]} {args[1] if len(args) > 1 else ''}: "
                           + out.stderr.decode("utf-8", "replace").strip()[-300:])
    return out.stdout.decode("utf-8", "replace")


def tab(text):
    lines = text.split("\n")
    head = lines[0].split("\t") if lines and lines[0] else []
    return [dict(zip(head, line.split("\t"))) for line in lines[1:] if line]


def plain_name(name):
    """A folder name without differences that do not matter: case, hyphens, spacing and how accents are stored."""
    return re.sub(r"[\s_-]+", " ", unicodedata.normalize("NFC", name)).strip().lower()


KIND_BY_NAME = {plain_name(name): kind for kind, names in KINDS.items() for name in names}


def kind_of(folder):
    return KIND_BY_NAME.get(plain_name(folder.split("/", 1)[0]), "other")


def merge_target(folder):
    """The default folder that a mail app's own version of it ("Deleted Messages") belongs in, or "". Only top-level
    folders: a subfolder was made by someone, whatever it is called."""
    target = DEFAULTS.get(kind_of(folder), "")
    return target if target and "/" not in folder and folder != target else ""


def decode(value, limit=200):
    value = re.sub(r"\s+", " ", value or "").strip()
    if "=?" in value:
        try:
            value = str(email.header.make_header(email.header.decode_header(value)))
        except Exception:
            pass
    return value[:limit]


def unsub_links(value):
    http = mailto = ""
    for link in re.findall(r"<([^>]+)>", value or ""):
        link = link.strip()
        if not http and re.match(r"https?://", link, re.I) and len(link) < 2000:
            http = link
        elif not mailto and link.lower().startswith("mailto:") and len(link) < 500:
            mailto = link
    return http, mailto


def mailing_list(list_id, list_post, one_click):
    """A real mailing list (discussion or announcements), not a newsletter."""
    return bool(list_id and list_post and not one_click and not NEWSLETTER_LIST.search(list_id))


def classify(h, addr, subject, bulk_sender=False):
    """Category of one message. bulk_sender: most mail from this address carries an unsubscribe link."""
    domain = addr.rsplit("@", 1)[-1]
    local = addr.split("@", 1)[0]
    unsub = h.get("list-unsubscribe")
    if any(domain == d or domain.endswith("." + d) for d in SOCIAL):
        return "social"
    if mailing_list(h.get("list-id"), h.get("list-post"), h.get("list-unsubscribe-post")):
        return "updates"
    # One-click unsubscribe (required for bulk senders by Gmail and Yahoo since 2024) and newsletter-style sender names
    # are marketing, whatever the subject says.
    marketing = (NEWS_FROM.match(local) or NEWS_DOMAIN.match(domain) or "one-click" in (h.get("list-unsubscribe-post") or "").lower())
    if not marketing and (TRANSACTION_FROM.match(local) or TRANSACTION.search(subject)):
        return "transactions"
    if marketing or bulk_sender or unsub or h.get("list-id"):
        return "promotions"
    # Precedence alone is not marketing: older mailing lists say "list" without a List-Id, and registrars, ticket systems
    # and auto-replies say "bulk" or "junk" so that vacation replies are not sent back.
    precedence = (h.get("precedence") or "").strip().lower()
    if precedence == "list":
        return "updates"
    if (AUTOMATED_FROM.match(local) or (h.get("auto-submitted") or "no").strip().lower() != "no"
            or h.get("feedback-id") or precedence in ("bulk", "junk")):
        return "promotions" if PROMO_SUBJECT.search(subject) else "updates"
    return "primary"


def read_json(path):
    try:
        d = sf.read_json(path)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log(f"{os.path.basename(path)} not used: {e}")
        return {}


def load_types():
    """{domain: kind of business}: the fixed lists, what was looked up with certainty, and an administrator's choices."""
    out = dict(sender_lookup.KNOWN)
    out.update((d, x["type"]) for d, x in read_json(SENDERS_FILE).get("domains", {}).items() if x.get("status") == "sure")
    out.update((d, x["type"]) for d, x in read_json(SENDERS_CHOSEN).items() if isinstance(x, dict) and x.get("type"))
    return out


def type_of(domain, types):
    parts = domain.split(".")
    for i in range(len(parts) - 1):
        t = types.get(".".join(parts[i:]))
        if t:
            return t
    return None


def refine(cat, types, addr, subject, has_list, flags, advertiser=0):
    """The category given what kind of business the sender is. It changes cat only with a positive reason.
    has_list: the message carries an unsubscribe link or List-Id. advertiser: much of what the address sends is
    advertising (see advertisers), so a shop's newsletter counts as one also when nothing in its headers says so. 2: its
    subjects say so often enough, which is enough for a company's address when the kind of business is not known."""
    local, _, domain = addr.rpartition("@")
    m = RELAY.match(local) if domain in ("icloud.com", "privaterelay.appleid.com") else None
    if m:
        local, domain = m.group(1), m.group(2).replace("_", ".")
    t = type_of(domain, types)
    if t != "personal" and t != "social" and cat not in ("transactions", "social") and ORDER_MAIL.search(subject) \
            and not ANSWER.search(subject) and not MARKETING.search(subject) and not PROMO_SUBJECT.search(subject) \
            and (cat != "primary" or AUTOMATED_FROM.match(local) or ROLE_FROM.match(local)):
        return "transactions"
    if t is None and advertiser == 2 and cat == "primary" and (ROLE_FROM.match(local) or AUTOMATED_FROM.match(local) or SENDING_HOST.match(domain)) \
            and not ANSWER.search(subject) and not NOTICE.search(subject) and not TO_YOU.search(subject):
        offer = PROMO_SUBJECT.search(subject) or OFFER_EXTRA.search(subject)
        if not offer and (AFTER_SALE.search(subject) or ORDER.search(subject) or RECEIPT.search(subject)):
            return "transactions"
        return cat if ACCOUNT.search(subject) and not offer else "promotions"
    if t is None or t == "platform":     # platform: a mailing service, not the business itself
        return cat
    bulk = bool(has_list or "F" in flags or NEWS_FROM.match(local) or NEWS_DOMAIN.match(domain) or MARKETING_HOST.match(domain))
    machine = bool(bulk or m or "A" in flags or "B" in flags or AUTOMATED_FROM.match(local))     # B: Precedence bulk, list or junk
    if t == "personal":
        return cat if machine else "primary"
    if t == "social":
        return "social"
    if cat == "transactions" or RECEIPT.search(subject):
        return "transactions"
    marketing = MARKETING.search(subject)
    if (TRANSACTION.search(subject) or TRANSACTION_FROM.match(local)) and not (
            cat == "promotions" and (marketing or ((t in SERVICE or t == "industry") and WEAK.search(subject)))):
        return "transactions"
    if t in ("shop", "marketplace", "food") and ORDER.search(subject) and not marketing:
        return "transactions"
    offer = PROMO_SUBJECT.search(subject) or OFFER_EXTRA.search(subject)
    if t == "shop":
        if AFTER_SALE.search(subject) and not marketing and not offer and not ANSWER.search(subject):
            return "transactions"
        machine = machine or (advertiser and not ANSWER.search(subject) and not TO_YOU.search(subject))
    elif t not in SERVICE and offer and advertiser and not ANSWER.search(subject) and not TO_YOU.search(subject):
        machine = True
    elif t in ("entertainment", "leisure", "travel", "food", "marketplace") and SENDING_HOST.match(domain) \
            and (advertiser or NEWSLETTER_HOST.match(domain)) \
            and not ANSWER.search(subject) and not TO_YOU.search(subject) and not ORDER.search(subject):
        machine = bulk = True       # email.example.com: where newsletters are sent from
    if ACCOUNT.search(subject) and not offer:
        return cat if cat == "primary" else "updates"
    if NOTICE.search(subject) or not machine:
        return cat
    if t == "news":
        return "updates"
    if t == "shop":
        return "promotions"
    if t in SERVICE:
        return "promotions" if offer or ADVERT.search(subject) else "updates"
    return "promotions" if offer or (cat == "primary" and bulk) else cat


def news_senders(db, content):
    """Addresses that send news rather than offers: at least 5 messages, most subjects listing several headlines,
    few mentioning offers."""
    q = ",".join("?" * len(content))
    counts = {}
    for addr, subject in db.execute(f"SELECT addr, subject FROM msgs WHERE folder IN ({q}) AND addr != ''", content):
        c = counts.setdefault(addr, [0, 0, 0])
        c[0] += 1
        c[1] += len(HEADLINES.findall(subject or "")) >= 2
        c[2] += bool(OFFER_SUBJECT.search(subject or ""))
    return {a for a, (n, h, o) in counts.items() if n >= 5 and h >= 0.5 * n and o < 0.35 * n}


def advertisers(db, content):
    """{address or host: 1 or 2} for those that advertise, judged by all their mail (at least 5 messages); hosts only when
    they just send newsletters (email.example.com). 1: a third or more has an
    unsubscribe link, offer wording or "newsletter" in the subject. 2: 30% or more has such a subject. See refine.
    Someone who answers mail is a person and not among them."""
    q = ",".join("?" * len(content))
    counts = {}
    for addr, subject, link in db.execute(f"SELECT addr, subject, unsub_http != '' OR unsub_mailto != '' FROM msgs "
                                          f"WHERE folder IN ({q}) AND addr != ''", content):
        said = bool((PROMO_SUBJECT.search(subject or "") or NEWSLETTER.search(subject or "")) and not TO_YOU.search(subject or ""))
        host = addr.rpartition("@")[2]
        for who in (addr, host) if SENDING_HOST.match(host) else (addr,):
            c = counts.setdefault(who, [0, 0, 0, 0])
            c[0] += 1
            c[1] += bool(link or said)
            c[2] += said
            c[3] += bool(ANSWER.search(subject or ""))
    return {a: 2 if said * 10 >= n * 3 else 1 for a, (n, k, said, answers) in counts.items()
            if n >= 5 and (k * 3 >= n or said * 10 >= n * 3) and answers * 20 <= n}


def notifiers(db, content):
    """Addresses that only send notices ("You have a new message"): at least 20 messages with the same few subjects, numbers
    aside, and hardly an answer among them. Not for addresses at a mail provider, which belong to people."""
    q = ",".join("?" * len(content))
    seen = {}
    for addr, subject in db.execute(f"SELECT addr, subject FROM msgs WHERE folder IN ({q}) AND addr != ''", content):
        c = seen.setdefault(addr, [0, 0, set()])
        c[0] += 1
        c[1] += bool(ANSWER.search(subject or ""))
        c[2].add(re.sub(r"\d+", "0", subject or "").strip().lower())
    return {a for a, (n, answers, subjects) in seen.items()
            if n >= 20 and answers * 100 <= n and len(subjects) * 100 <= n * 15 and a.rpartition("@")[2] not in SHARED}


def recategorize(db, content):
    """Sorts all cached mail again with what is known per sender: an address whose mail mostly carries an
    unsubscribe link is a bulk sender, so its mail without one (a shop's newsletter with the link only in the
    body, say) counts as promotions too, unless it reads as a receipt. News newsletters go to updates, the kind of
    business refines the result where it is known, and a category the user chose for a sender beats all of it."""
    changes = [(new, folder, uid) for folder, uid, _, cat, new, _, _ in sort_mail(db, content, load_types()) if new != cat]
    db.executemany("UPDATE msgs SET cat = ? WHERE folder = ? AND uid = ?", changes)
    return len(changes)


class Pretend:
    """The table of types, but with domain (and everything under it) as kind, or as unknown when kind is ""."""
    def __init__(self, types, domain, kind):
        self.types, self.domain, self.kind = types, domain, kind

    def __bool__(self):
        return True

    def get(self, name, default=None):
        if name == self.domain:
            return self.kind or default
        return default if name.endswith("." + self.domain) else self.types.get(name, default)


def sort_mail(db, content, types, what_if=None):
    """-> (folder, uid, addr, stored category, category now, {type: category with that type}, received) for every message in
    content. what_if {domain: [type, ...]} sorts that domain's mail again as if it were each of those types ("" for none),
    which tells an administrator what choosing one would change."""
    if not content:
        return
    q = ",".join("?" * len(content))
    bulk = {a for (a,) in db.execute(
        f"SELECT addr FROM msgs WHERE folder IN ({q}) AND addr != '' GROUP BY addr HAVING COUNT(*) >= 3 AND "
        f"AVG(unsub_http != '' OR unsub_mailto != '') >= 0.5", content)}
    news = news_senders(db, content)
    adverts, notices = advertisers(db, content), notifiers(db, content)
    chosen = dict(db.execute("SELECT k, cat FROM overrides"))
    for folder, uid, addr, subject, lid, http, mailto, one_click, flags, cat, received in db.execute(
            f"SELECT folder, uid, addr, subject, list_id, unsub_http, unsub_mailto, one_click, flags, cat, received FROM msgs "
            f"WHERE folder IN ({q})", content).fetchall():
        base = classify(headers_from_row(lid, http, mailto, one_click, flags or ""), addr, subject, addr in bulk)
        if base == "promotions" and addr in news:
            base = "updates"
        notice = base == "primary" and addr in notices
        if notice:
            base = "updates"
        own = chosen.get("list:" + lid) if lid and ("list:" + lid) in chosen else chosen.get("from:" + addr)
        typed = not mailing_list(lid, "P" in (flags or ""), one_click)

        def sort(kinds):
            new = refine(base, kinds, addr, subject or "", bool(http or mailto or lid), flags or "", max(adverts.get(addr, 0), adverts.get(addr.rpartition("@")[2], 0))) if kinds and typed else base
            return own or ("updates" if notice and new == "primary" else new)
        alts = {}
        dom = what_if and sender_lookup.registrable(addr.rpartition("@")[2])
        if dom and dom in what_if:
            for t in what_if[dom]:
                alts[t] = sort(Pretend(types, dom, t))
        yield folder, uid, addr, cat, sort(types), alts, received


def flags_of(h):
    """The headers classify() needs that are not kept as columns, as letters."""
    return ("P" if h.get("list-post") else "") + \
        ("B" if (h.get("precedence") or "").strip().lower() in ("bulk", "list", "junk") else "") + \
        ("A" if (h.get("auto-submitted") or "no").strip().lower() != "no" else "") + \
        ("F" if h.get("feedback-id") else "")


def headers_from_row(list_id, http, mailto, one_click, flags):
    return {"list-id": list_id, "list-unsubscribe": http or mailto, "list-unsubscribe-post": "one-click" if one_click else "",
            "list-post": "x" if "P" in flags else "", "precedence": "bulk" if "B" in flags else "",
            "auto-submitted": "auto" if "A" in flags else "", "feedback-id": "x" if "F" in flags else ""}


def open_cache(user):
    os.makedirs(CACHE, mode=0o700, exist_ok=True)
    key = hashlib.sha256(user.encode()).hexdigest()[:32]
    lock = open(f"{CACHE}/{key}.lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    db = sqlite3.connect(f"{CACHE}/{key}.sqlite")
    db.create_function("company", 1, company, deterministic=True)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v INTEGER)")
    meta = dict(db.execute("SELECT k, v FROM meta"))
    if meta.get("schema") != SCHEMA:
        db.executescript("DROP TABLE IF EXISTS msgs; DROP TABLE IF EXISTS folders; DROP TABLE IF EXISTS states;")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS folders (name TEXT PRIMARY KEY, uidvalidity INTEGER);
        CREATE TABLE IF NOT EXISTS states (folder TEXT PRIMARY KEY, state TEXT);
        CREATE TABLE IF NOT EXISTS msgs (folder TEXT, uid INTEGER, size INTEGER, received INTEGER, seen INTEGER,
            addr TEXT, name TEXT, subject TEXT, list_id TEXT, unsub_http TEXT, unsub_mailto TEXT, one_click INTEGER,
            flags TEXT, cat TEXT, PRIMARY KEY (folder, uid));
        CREATE INDEX IF NOT EXISTS msgs_sender ON msgs (addr);
        CREATE TABLE IF NOT EXISTS overrides (k TEXT PRIMARY KEY, cat TEXT);
        CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, data TEXT);
        CREATE TABLE IF NOT EXISTS marked (folder TEXT, uid INTEGER, PRIMARY KEY (folder, uid)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS moved (job TEXT, uid INTEGER, size INTEGER, received INTEGER, origin TEXT, PRIMARY KEY (job, uid)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS kept (received INTEGER, size INTEGER, PRIMARY KEY (received, size)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS sentby (uid INTEGER PRIMARY KEY, size INTEGER, received INTEGER, addr TEXT, name TEXT, subject TEXT);
    """)
    # marked: starred or answered. moved: what each clean-up put in Trash (uid there) and where it was.
    # kept: what the user put back, which a regular clean-up then leaves alone. sentby: who the moved messages in Trash
    # are from, to put back some senders only.
    if not meta.get("marks"):
        db.execute("DELETE FROM states")        # reads the flags of every folder once
        db.execute("INSERT OR REPLACE INTO meta VALUES ('marks', 1)")
    db.execute("UPDATE overrides SET cat = 'updates' WHERE cat = 'forums'")     # a category until December 2026
    if meta.get("schema") == SCHEMA and meta.get("classifier") != CLASSIFIER:
        rows = db.execute("SELECT folder, uid, addr, subject, list_id, unsub_http, unsub_mailto, one_click, flags FROM msgs "
                          "WHERE cat != ''").fetchall()
        db.executemany("UPDATE msgs SET cat = ? WHERE folder = ? AND uid = ?",
                       [(classify(headers_from_row(l, h, m, o, f or ""), a, sj), fo, u) for fo, u, a, sj, l, h, m, o, f in rows])
    db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [("schema", SCHEMA), ("classifier", CLASSIFIER)])
    db.commit()
    return db, lock, key


def uid_set(uids):
    """Sorted uids as an IMAP set: 1:5,8,10:20."""
    out, start, prev = [], None, None
    for u in uids:
        if start is None:
            start = prev = u
        elif u == prev + 1:
            prev = u
        else:
            out.append(f"{start}:{prev}" if prev > start else str(start))
            start = prev = u
    if start is not None:
        out.append(f"{start}:{prev}" if prev > start else str(start))
    return ",".join(out)


def fetch_headers(user, folder, uids):
    fields = "uid " + " ".join("hdr." + h for h in HEADERS)
    out = []
    for i in range(0, len(uids), CHUNK):
        spec = uid_set(uids[i:i + CHUNK])
        try:
            rows = json.loads(doveadm("-f", "json", "fetch", "-u", user, fields, "mailbox", folder, "uid", spec) or "[]")
        except ValueError:
            rows = []
        out.extend(rows)
    return out


def scan_folder(db, user, folder, status):
    """Brings the cache for one folder up to date; returns how many headers it had to read."""
    validity = int(status.get("uidvalidity") or 0)
    known = db.execute("SELECT uidvalidity FROM folders WHERE name = ?", (folder,)).fetchone()
    if not known or known[0] != validity:
        db.execute("DELETE FROM msgs WHERE folder = ?", (folder,))
        db.execute("INSERT OR REPLACE INTO folders VALUES (?, ?)", (folder, validity))
    db.execute("DELETE FROM marked WHERE folder = ?", (folder,))
    if int(status.get("messages") or 0) == 0:
        db.execute("DELETE FROM msgs WHERE folder = ?", (folder,))
        return 0
    # Size, dates and flags come from Dovecot's index: cheap enough to read in full every time.
    now, marked = {}, []
    for r in tab(doveadm("-f", "tab", "fetch", "-u", user, "uid size.virtual date.received.unixtime flags", "mailbox", folder)):
        try:
            now[int(r["uid"])] = (int(r["size.virtual"] or 0), int(r["date.received.unixtime"] or 0),
                                  1 if "\\Seen" in r.get("flags", "") else 0)
            if "\\Flagged" in r.get("flags", "") or "\\Answered" in r.get("flags", ""):
                marked.append((folder, int(r["uid"])))
        except (KeyError, ValueError):
            continue
    db.executemany("INSERT OR IGNORE INTO marked VALUES (?, ?)", marked)
    cached = {u for (u,) in db.execute("SELECT uid FROM msgs WHERE folder = ?", (folder,))}
    gone = cached - set(now)
    if gone:
        db.executemany("DELETE FROM msgs WHERE folder = ? AND uid = ?", [(folder, u) for u in gone])
    db.executemany("UPDATE msgs SET seen = ? WHERE folder = ? AND uid = ?",
                   [(v[2], folder, u) for u, v in now.items() if u in cached])
    new = sorted(set(now) - cached)
    if not new:
        return 0
    kind = kind_of(folder)
    if kind in ("trash", "junk"):
        # Only counted, never listed: no need to read headers (and moving thousands to Trash stays quick).
        db.executemany("INSERT OR REPLACE INTO msgs VALUES (?,?,?,?,?,'','','','','','',0,'','')",
                       [(folder, u, *now[u]) for u in new])
        return 0
    content = kind in CONTENT
    rows = []
    for h in fetch_headers(user, folder, new):
        try:
            uid = int(h.get("uid"))
        except (TypeError, ValueError):
            continue
        if uid not in now:
            continue
        hd = {k: h.get("hdr." + k) or "" for k in HEADERS}
        name, addr = email.utils.parseaddr(decode(hd["from"], 400))
        addr = addr.lower()[:200]
        subject = decode(hd["subject"])
        http, mailto = unsub_links(hd["list-unsubscribe"])
        list_id = (re.search(r"<([^>]+)>", hd["list-id"]) or re.search(r"(.+)", hd["list-id"] or " "))
        list_id = list_id.group(1).strip().lower()[:200] if hd["list-id"] else ""
        size, received, seen = now[uid]
        rows.append((folder, uid, size, received, seen, addr, decode(name, 120), subject, list_id, http, mailto,
                     1 if "one-click" in hd["list-unsubscribe-post"].lower() else 0, flags_of(hd),
                     classify(hd, addr, subject) if content else ""))
    db.executemany("INSERT OR REPLACE INTO msgs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def scan(user, sort=True, publish=True):
    """Updates the cache for one mailbox; returns (its overview, headers read). Only folders that changed are read.
    A clean-up needs neither a new sorting (sort) before and after it, nor the whole overview (publish) beforehand."""
    db, lock, key = open_cache(user)
    try:
        statuses = tab(doveadm("-f", "tab", "mailbox", "status", "-u", user,
                               "messages vsize unseen uidvalidity uidnext highestmodseq", "*"))
        names = [s["mailbox"] for s in statuses if s.get("mailbox")]
        q = ",".join("?" * len(names))
        db.execute(f"DELETE FROM msgs WHERE folder NOT IN ({q})", names)
        db.execute(f"DELETE FROM folders WHERE name NOT IN ({q})", names)
        db.execute(f"DELETE FROM marked WHERE folder NOT IN ({q})", names)
        db.execute(f"DELETE FROM states WHERE folder NOT IN ({q})", names)
        before = dict(db.execute("SELECT folder, state FROM states"))
        cached = dict(db.execute("SELECT folder, COUNT(*) FROM msgs GROUP BY folder"))
        read = 0
        for s in statuses:
            name = s["mailbox"]
            # Any new, gone, read or unread message gives the folder a higher modseq.
            state = " ".join(str(s.get(k)) for k in ("uidvalidity", "uidnext", "highestmodseq", "messages"))
            if int(s.get("highestmodseq") or 0) > 1 and before.get(name) == state and cached.get(name, 0) == int(s.get("messages") or 0):
                continue
            read += scan_folder(db, user, name, s)
            db.execute("INSERT OR REPLACE INTO states VALUES (?, ?)", (name, state))
            db.commit()
        if sort:
            recategorize(db, [n for n in names if kind_of(n) in CONTENT])
            db.commit()
        if publish:
            summary = summarize(db, user, statuses)
            write_summary(key, summary)
        else:
            summary = {"folders": folder_list(statuses)}
        db.commit()     # the checkpoint is refused while a change is open, also one that changed nothing
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return summary, read
    finally:
        db.close()
        lock.close()


YEAR_SQL = "CAST(strftime('%Y', received, 'unixepoch') AS INTEGER)"


def top_senders(db, content, now, extra="", args=(), most=SENDERS, since=None):
    """The senders of each category with the most mail, the most bytes, and every newsletter that is rarely opened.
    A sender is a mailing list or an address; one that sends receipts and offers is listed in both categories, so
    either can be cleaned up without touching the other. extra narrows it to part of the mail (see match_filter).
    last90 counts the mail since since (default: the last 90 days); with an age filter that is the stretch just before it."""
    if not content:
        return []
    where = f"folder IN ({','.join('?' * len(content))}) AND cat != '' AND addr != ''{extra}"
    content = [*content, *args]
    rows = list(db.execute(
        f"SELECT cat, {SENDER_KEY} AS k, COUNT(*), SUM(size), SUM(1 - seen), SUM(received > ?), SUM(folder = 'INBOX'), "
        f"MAX(unsub_http != '' OR unsub_mailto != '' OR list_id != ''), MAX(received) "
        f"FROM msgs WHERE {where} GROUP BY cat, k", (now - 90 * 86400 if since is None else since, *content)))
    wanted = {}
    for cat in CATEGORIES:
        mine = [r for r in rows if r[0] == cat]
        for r in sorted(mine, key=lambda r: -r[2])[:most] + sorted(mine, key=lambda r: -r[3])[:SENDERS_LARGE] + \
                [r for r in mine if r[7] and r[2] >= 10 and r[4] >= 0.8 * r[2] and r[5]]:
            wanted[r[0], r[1]] = r
    # With one MAX() and no other aggregate, SQLite takes the bare columns from the newest message.
    newest = {(c, k): v for c, k, _, *v in db.execute(
        f"SELECT cat, {SENDER_KEY} AS k, MAX(received), addr, name, subject FROM msgs WHERE {where} GROUP BY cat, k", content)}
    unsub = {(c, k): v for c, k, _, *v in db.execute(
        f"SELECT cat, {SENDER_KEY} AS k, MAX(received), unsub_http, unsub_mailto, one_click FROM msgs WHERE {where} "
        f"AND (unsub_http != '' OR unsub_mailto != '') GROUP BY cat, k", content)}
    chosen = dict(db.execute("SELECT k, cat FROM overrides"))
    out = []
    for (cat, key), (_, _, n, b, unread, recent, inbox, listed, last) in wanted.items():
        addr, name, subject = newest[cat, key]
        http, mailto, one_click = unsub.get((cat, key), ("", "", 0))
        out.append({"key": key, "cat": cat, "from": addr, "name": name, "subject": subject, "messages": n, "bytes": b or 0,
                    "unread": unread or 0, "last": last, "last90": recent or 0, "inbox": inbox or 0, "newsletter": bool(listed),
                    "chosen": chosen.get(key, ""),
                    "unsubscribe": {"http": http, "mailto": mailto, "oneClick": bool(one_click)}})
    return sorted(out, key=lambda x: -x["messages"])


def match_filter(f, now):
    """Checks what the Clean up page is narrowed to: a folder, a category and an age, each optional. The age is one year,
    a year and all before it, or older than one of AGES. Returns (folder, category, age condition, its arguments), or
    None when the request is not valid. Mail without a date never matches an age."""
    folder, cat, year, upto, days = (f.get(k) for k in ("folder", "cat", "year", "upto", "days"))
    if folder is not None and (not isinstance(folder, str) or kind_of(folder) in ("trash", "junk")):
        return None
    if cat is not None and cat not in CATEGORIES:
        return None
    if year is not None and days is not None:
        return None
    if year is not None:
        if type(year) is not int or not 1970 <= year <= 2100 or type(upto) is not bool:
            return None
        return folder, cat, f"received > 0 AND {YEAR_SQL} {'<=' if upto else '='} ?", (year,)
    if days is not None:
        if type(days) is not int or days not in AGES:
            return None
        return folder, cat, "received > 0 AND received < ?", (now - days * 86400,)
    return folder, cat, "", ()


def recent_window(f, now):
    """The stretch a sender's "recent" mail is counted in: the last 90 days, or with an age filter the stretch just before
    it, as long as the age itself (older than 6 months: the 6 months before that), or the last 90 days of a year."""
    if f.get("days") is not None:
        end = now - f["days"] * 86400
        return end - f["days"] * 86400, end
    if f.get("year") is not None:
        end = min(now, int(time.mktime((f["year"] + 1, 1, 1, 0, 0, 0, 0, 0, -1))))
        return end - 90 * 86400, end
    return now - 90 * 86400, now


def explore(db, folders, f, lists=True):
    """What matches a filter, split by folder, category and year. Each split leaves out its own part of the filter, so
    the other choices stay visible. With lists also the senders and the largest messages that match."""
    now = int(time.time())
    folder, cat, age, age_args = match_filter(f, now)
    kinds = {n: kind_of(n) for n in folders}
    kept = [n for n, k in kinds.items() if k not in ("trash", "junk")]
    out = {"folders": {}, "cats": {}, "years": {}}
    total = {"messages": 0, "bytes": 0, "unread": 0, "first": 0, "last": 0, "big": [0, 0], "parts": {}}
    newest = 0

    def add(split, key, part, n, b, unread):
        x = out[split].setdefault(key, {"messages": 0, "bytes": 0, "unread": 0, "parts": {}})
        x["messages"] += n
        x["bytes"] += b
        x["unread"] += unread
        p = x["parts"].setdefault(part, [0, 0])
        p[0] += n
        p[1] += b

    for name, c, year, fits, n, b, unread, first, last, big, big_bytes in db.execute(
            f"SELECT folder, cat, CASE WHEN received > 0 THEN {YEAR_SQL} ELSE 0 END, ({age or '1'}), COUNT(*), SUM(size), "
            f"SUM(1 - seen), MIN(NULLIF(received, 0)), MAX(received), SUM(size >= {BIG}), SUM(CASE WHEN size >= {BIG} THEN size ELSE 0 END) "
            f"FROM msgs WHERE folder IN ({','.join('?' * len(kept)) or chr(39) * 2}) GROUP BY 1, 2, 3, 4", (*age_args, *kept)):
        part = c or kinds[name]                     # sent mail and drafts have no category
        newest = max(newest, last or 0)
        in_folder, in_cat = folder is None or name == folder, cat is None or c == cat
        if in_cat and fits:
            add("folders", name, part, n, b, unread)
        if in_folder and fits:
            add("cats", part, part, n, b, unread)
        if in_folder and in_cat and year:
            add("years", year, part, n, b, unread)
        if in_folder and in_cat and fits:
            total["messages"] += n
            total["bytes"] += b
            total["unread"] += unread
            total["first"] = min(filter(None, (total["first"], first)), default=0)
            total["last"] = max(total["last"], last or 0)
            total["big"] = [total["big"][0] + big, total["big"][1] + big_bytes]
            p = total["parts"].setdefault(part, [0, 0])
            p[0] += n
            p[1] += b
    out = {**out, "total": total, "newest": newest}     # newest: clean-ups leave what arrived after this alone
    content = [n for n in kept if kinds[n] in CONTENT and folder in (None, n)]
    extra = (" AND cat = ?" if cat else "") + (f" AND {age}" if age else "")
    args = (*([cat] if cat else []), *age_args)
    out["senderCount"] = sum(n for (n,) in db.execute(
        f"SELECT COUNT(DISTINCT {SENDER_KEY}) FROM msgs WHERE folder IN ({','.join('?' * len(content)) or chr(39) * 2}) "
        f"AND cat != '' AND addr != ''{extra} GROUP BY cat", (*content, *args)))
    if lists:
        here = [folder] if folder else kept
        start, end = recent_window(f, now)
        out["recent"] = [start, end]
        out["senders"] = top_senders(db, content, now, extra, args, FOLDER_SENDERS, start)
        out["large"] = [{"folder": n, "uid": u, "size": s, "received": r, "from": a, "name": nm, "subject": sj, "cat": c or kinds[n]}
                        for n, u, s, r, a, nm, sj, c in db.execute(
                            f"SELECT folder, uid, size, received, addr, name, subject, cat FROM msgs WHERE folder IN "
                            f"({','.join('?' * len(here)) or chr(39) * 2}){extra} ORDER BY size DESC LIMIT {LARGE}", (*here, *args))]
    return out


def folder_list(statuses):
    return [{"name": s["mailbox"], "kind": kind_of(s["mailbox"]), "messages": int(s.get("messages") or 0),
             "bytes": int(s.get("vsize") or 0), "unread": int(s.get("unseen") or 0), "mergeInto": merge_target(s["mailbox"])}
            for s in statuses]


def trash_of(folders):
    """The folder deleted mail goes to: {name: kind} -> its name, or None."""
    return "Trash" if folders.get("Trash") == "trash" else next((n for n, k in folders.items() if k == "trash"), None)


def can_go_back(db, trash):
    """{clean-up: messages it moved that are still in Trash}"""
    return dict(db.execute("SELECT job, COUNT(*) FROM moved v JOIN msgs m ON m.folder = ? AND m.uid = v.uid AND m.size = v.size "
                           "AND m.received = v.received GROUP BY job", (trash or "",)))


DAILY_DAYS = 400    # how long the daily sizes per category are kept


def remember_sizes(db, now, folders, content):
    """Bytes per category (and in Sent, Trash and so on), one line a day, so reports can tell what grew.
    [{"day", "rules", sizes...}], oldest first; "rules" changes when mail is sorted differently, which is not growth."""
    sizes = {"rules": CLASSIFIER}
    for f in folders:
        if f["kind"] not in CONTENT:
            sizes[f["kind"]] = sizes.get(f["kind"], 0) + f["bytes"]
    marks = ",".join("?" * len(content)) or "''"
    for cat, b in db.execute(f"SELECT cat, SUM(size) FROM msgs WHERE folder IN ({marks}) GROUP BY cat", content):
        sizes[cat or "primary"] = sizes.get(cat or "primary", 0) + (b or 0)
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    db.execute("INSERT OR REPLACE INTO daily VALUES (?, ?)", (day, json.dumps(sizes, separators=(",", ":"))))
    db.execute("DELETE FROM daily WHERE day < ?", (time.strftime("%Y-%m-%d", time.gmtime(now - DAILY_DAYS * 86400)),))
    db.commit()
    return [{"day": d, **json.loads(v)} for d, v in db.execute("SELECT day, data FROM daily ORDER BY day")]


def arrived(db, now, content):
    """{day: {category: messages}} for the last 70 days, of the mail that is still there."""
    marks = ",".join("?" * len(content)) or "''"
    out = {}
    for day, cat, n in db.execute(f"SELECT strftime('%Y-%m-%d', received, 'unixepoch'), cat, COUNT(*) FROM msgs WHERE folder IN ({marks}) "
                                  "AND received > ? GROUP BY 1, 2", (*content, now - 70 * 86400)):
        out.setdefault(day, {})[cat or "primary"] = n
    return out


def summarize(db, user, statuses):
    now = int(time.time())
    folders = folder_list(statuses)
    newest = dict(db.execute("SELECT folder, MAX(received) FROM msgs GROUP BY folder"))
    for f in folders:
        f["newest"] = newest.get(f["name"]) or 0
    folders.sort(key=lambda f: -f["bytes"])
    kinds = {f["name"]: f["kind"] for f in folders}
    content = [f["name"] for f in folders if f["kind"] in CONTENT]
    kept = [f["name"] for f in folders if f["kind"] not in ("trash", "junk")]
    qc = ",".join("?" * len(content)) or "''"
    qk = ",".join("?" * len(kept)) or "''"

    # What each category holds that is older than each of AGES, for "Quick ways to make room".
    sums = ", ".join("SUM(received < ?), SUM(CASE WHEN received < ? THEN size ELSE 0 END)" for _ in AGES)
    older = {str(d): {} for d in AGES}
    for cat, *v in db.execute(f"SELECT cat, {sums} FROM msgs WHERE folder IN ({qc}) AND received > 0 GROUP BY cat",
                              (*[now - d * 86400 for d in AGES for _ in (0, 1)], *content)):
        for i, d in enumerate(AGES):
            if v[2 * i]:
                older[str(d)][cat] = {"messages": v[2 * i], "bytes": v[2 * i + 1] or 0}

    buckets = []
    for label, lo, hi in (("Under 100 KiB", 0, 100 * 1024), ("100 KiB – 1 MiB", 100 * 1024, 1024 ** 2),
                          ("1 – 10 MiB", 1024 ** 2, 10 * 1024 ** 2), ("Over 10 MiB", 10 * 1024 ** 2, 1 << 62)):
        n, b = db.execute(f"SELECT COUNT(*), COALESCE(SUM(size), 0) FROM msgs WHERE folder IN ({qk}) AND size >= ? AND size < ?",
                          (*kept, lo, hi)).fetchone()
        buckets.append({"label": label, "messages": n, "bytes": b})

    large = [{"folder": f, "uid": u, "size": s, "received": r, "seen": bool(se), "from": a, "name": nm, "subject": sj,
              "cat": c or kinds.get(f, "other")}
             for f, u, s, r, se, a, nm, sj, c in db.execute(
                 f"SELECT folder, uid, size, received, seen, addr, name, subject, cat FROM msgs WHERE folder IN ({qk}) "
                 f"ORDER BY size DESC LIMIT {LARGE}", kept)]

    senders = top_senders(db, content, now)
    history = remember_sizes(db, now, folders, content)

    return {"generated": now, "user": user, "folders": folders, "olderThan": older,
            "olderThanYear": older["365"], "history": history, "arrived": arrived(db, now, content), "sizes": buckets, "large": large,
            "senders": senders, "explore": explore(db, [f["name"] for f in folders], {}, lists=False), "trainingFolder": "Junk",
            "back": can_go_back(db, trash_of(kinds)),
            "otherJunk": [f["name"] for f in folders if f["kind"] == "junk" and f["name"] != "Junk" and f["messages"]]}


def write_summary(key, summary):
    sf.folder(OUT, APP_UID, APP_UID, 0o700)
    sf.write_json(f"{OUT}/{key}.json", summary, APP_UID, APP_UID, separators=(",", ":"))


def resume_jobs():
    """Clean-ups that were still waiting when the server restarted, and log entries that have had their time: the service
    that runs clean-ups takes care of both."""
    old = time.time() - JOB_DAYS * 86400
    for name in sf.names(JOBS):
        try:
            left = any(j["status"] in ("waiting", "working") or j["at"] <= old for j in sf.read_json(os.path.join(JOBS, name)))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if left:
            sf.write_json(f"{BASE}/data/insights/mactions/wake", {}, APP_UID, APP_UID)     # its path unit sees this
            return


def main():
    d = json.load(open(DIRECTORY))
    users = [m["username"] for m in d["mailboxes"] if m["active"]]
    if len(sys.argv) > 1:
        users = [u for u in users if u == sys.argv[1].lower()]
    keep = {hashlib.sha256(u.encode()).hexdigest()[:32] for u in (m["username"] for m in d["mailboxes"])}
    for folder in (CACHE, OUT, JOBS, SHOWN):   # mailboxes that were deleted in mailcow
        for name in sf.names(folder):
            if name.split(".", 1)[0] not in keep:
                sf.remove(os.path.join(folder, name))
    failed = 0
    for user in users:
        t = time.time()
        try:
            summary, read = scan(user)
            log(f"{user}: {sum(f['messages'] for f in summary['folders'])} messages, {read} new read, {time.time() - t:.0f} s")
        except Exception as e:
            failed += 1
            log(f"{user}: failed: {e}")
    resume_jobs()
    sys.exit(1 if failed and failed == len(users) else 0)


if __name__ == "__main__":
    main()
