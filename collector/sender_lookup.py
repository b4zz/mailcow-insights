#!/usr/bin/env python3
"""Finds out what kind of business owns a domain: reads its homepage and "About us" page, once, the way a polite crawler
does (robots.txt is respected), and asks Wikidata (CC0) which organization the website belongs to.

Started by sender_types.py as an unprivileged user, because it reads pages that anyone can have made: domains come in on
stdin as a JSON list, what was found goes out on stdout. It has no access to mail or to Insights' data, and only
connects to public addresses, so a domain cannot point it at something inside the server's own network.

Signs found are called evidence: (source, rule, strength 0..1, the words or labels behind it). sender_types.py turns
them into an answer.
"""
import html.parser
import http.client
import ipaddress
import json
import threading
import re
import socket
import ssl
import sys
import time
import urllib.parse
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor

USER_AGENT = "mailcow-insights/1.0 (sender type lookup, reads one or two pages per site)"
MAX_BYTES = 1_500_000
PARALLEL = 8
BATCH = 40              # domains per Wikidata query

# Domains that need no lookup, one registrable domain each.
LISTS = {
    # send mail for other companies: never the sender's own business
    "platform": """
        mailchimp.com mcsv.net mcdlv.net list-manage.com rsgsv.net mandrillapp.com sendgrid.net sendgrid.com
        amazonses.com mailgun.org mailgun.net sparkpostmail.com exacttarget.com klaviyomail.com hubspotemail.net
        hubspotlinks.com customeriomail.com postmarkapp.com sendinblue.com brevosend.com mailjet.com createsend.com
        cmail19.com cmail20.com constantcontact.com ccsend.com emarsys.net responsys.net apsis.one mailerlite.com
        mlsend.com substack.com shopifyemail.com""",
    # mailbox providers for people
    "personal": """
        gmail.com googlemail.com outlook.com hotmail.com live.com msn.com yahoo.com ymail.com icloud.com me.com
        mac.com aol.com gmx.com gmx.net gmx.de web.de proton.me protonmail.com pm.me mail.com fastmail.com hey.com
        zoho.com yandex.ru yandex.com mail.ru qq.com 163.com 126.com naver.com hotmail.dk live.dk outlook.dk
        yahoo.dk hotmail.co.uk yahoo.co.uk hotmail.de hotmail.fr orange.fr free.fr libero.it seznam.cz wp.pl o2.pl""",
    "social": """
        facebook.com facebookmail.com instagram.com threads.net linkedin.com twitter.com x.com tiktok.com
        pinterest.com reddit.com redditmail.com snapchat.com discord.com tumblr.com quora.com meetup.com strava.com
        nextdoor.com vk.com bsky.app mastodon.social""",
    "marketplace": """
        amazon.com amazon.de amazon.co.uk amazon.fr amazon.se ebay.com ebay.de ebay.co.uk aliexpress.com etsy.com
        temu.com wish.com vinted.com vinted.dk dba.dk blocket.se finn.no tori.fi leboncoin.fr kleinanzeigen.de
        marktplaats.nl craigslist.org kickstarter.com indiegogo.com""",
    # authorities whose domain does not say so (see GOV below)
    "authority": """
        europa.eu borger.dk skat.dk virk.dk sundhed.dk politi.dk mitid.dk digst.dk skatteverket.se verksamt.se
        altinn.no skatteetaten.no nav.no bund.de service.gov.uk""",
}
KNOWN = {d: kind for kind, names in LISTS.items() for d in names.split()}

# Country domains where names are registered one level down: example.co.uk, example.com.au, example.or.jp.
SECOND = re.compile(r"^(?:com?|net|org|gov|gob|gouv|govt|gv|go|mil|edu|ac|or|ne|nom|sch|nhs|police|ltd|plc|asso)$")
DOMAIN = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
GOV = re.compile(r"\.(?:gov|mil|(?:gov|gouv|gob|go|govt|gv|gc|mil|admin|bund)\.[a-z]{2})$")
EDU = re.compile(r"\.(?:edu|(?:edu|ac)\.[a-z]{2})$")


def registrable(name):
    """email.example.co.uk -> example.co.uk. None for anything that is not a normal domain."""
    name = (name or "").strip().lower().rstrip(".")
    if not DOMAIN.match(name):
        return None
    parts = name.split(".")
    n = 3 if len(parts) > 2 and len(parts[-1]) == 2 and SECOND.match(parts[-2]) else 2
    return ".".join(parts[-n:])


def by_name(domain):
    """What the domain itself gives away, without looking anything up."""
    if domain in KNOWN:
        return [("lists", "LIST_" + KNOWN[domain].upper(), 1.0, [])]
    if GOV.search(domain):
        return [("domain", "DOMAIN_GOV", 1.0, [])]
    return [("domain", "DOMAIN_EDU", 1.0, [])] if EDU.search(domain) else []


# ---------------------------------------------------------------- the network, public addresses only

def connect(address, timeout=None, source_address=None, **_):
    """Replaces socket.create_connection: every address is checked right before it is used."""
    last = OSError("no public address")
    for family, kind, proto, _, to in socket.getaddrinfo(address[0], address[1], 0, socket.SOCK_STREAM):
        ip = ipaddress.ip_address(to[0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            continue
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(to)
            return sock
        except OSError as e:
            sock.close()
            last = e
    raise last


class Refused(RuntimeError):
    """The site answered and said no."""


def request(url, method="GET", body=None, headers=None, timeout=15, limit=MAX_BYTES, hops=6):
    """-> (final url, status, headers, body). Follows redirects; gives up after about three times the timeout."""
    until = time.monotonic() + 3 * timeout
    for _ in range(hops):
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.port not in (None, 80, 443):
            raise Refused("redirects to an address that is not a normal web page")
        host = u.hostname.encode("idna").decode()
        # With certificate checks (create_default_context).
        # nosemgrep: python.lang.security.audit.httpsconnection-detected.httpsconnection-detected
        c = (http.client.HTTPSConnection(host, u.port, timeout=timeout, context=ssl.create_default_context())
             if u.scheme == "https" else http.client.HTTPConnection(host, u.port, timeout=timeout))
        c._create_connection = connect
        try:
            path = urllib.parse.quote(u.path or "/", safe="/%:@!$&'()*+,;=~-._") + ("?" + urllib.parse.quote(u.query, safe="/%:@!$&'()*+,;=~-._?") if u.query else "")
            c.request(method, path, body, {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **(headers or {})})
            r = c.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("location"):
                url = urllib.parse.urljoin(url, r.getheader("location").strip())
                continue
            data = b""
            while len(data) <= limit:
                part = r.read1(65536)
                if not part:
                    break
                data += part
                if time.monotonic() > until:
                    raise TimeoutError("too slow")
            return url, r.status, r.headers, data
        finally:
            c.close()
    raise Refused("too many redirects")


# ---------------------------------------------------------------- a website

SCHEMA = {
    # A store type is the site saying it is a shop. Product and Offer markup only says it sells something, which
    # telecoms, energy companies and hosting firms do too.
    "SCHEMA_STORE": {"OnlineStore", "Store", "ClothingStore", "ElectronicsStore", "DepartmentStore", "GroceryStore",
                     "HomeGoodsStore", "ShoppingCenter", "BookStore", "ComputerStore", "FurnitureStore", "HardwareStore",
                     "JewelryStore", "MobilePhoneStore", "OutletStore", "PetStore", "ShoeStore", "SportingGoodsStore",
                     "ToyStore", "GardenStore", "LiquorStore", "OfficeEquipmentStore", "WholesaleStore"},
    "SCHEMA_PRODUCT": {"Product", "ProductGroup", "Offer", "AggregateOffer"},
    "SCHEMA_NEWS": {"NewsMediaOrganization", "NewsArticle", "ReportageNewsArticle", "AnalysisNewsArticle"},
    "SCHEMA_ARTICLE": {"Article", "BlogPosting", "Blog"},
    "SCHEMA_BANK": {"BankOrCreditUnion", "FinancialService", "FinancialProduct", "LoanOrCredit", "PaymentService"},
    "SCHEMA_INSURANCE": {"InsuranceAgency"},
    "SCHEMA_GOV": {"GovernmentOrganization", "GovernmentOffice", "GovernmentService"},
    "SCHEMA_TRAVEL": {"TravelAgency", "Airline", "Hotel", "LodgingBusiness", "Flight", "TouristTrip", "BusStation",
                      "TrainStation"},
    "SCHEMA_SOFTWARE": {"SoftwareApplication", "WebApplication", "MobileApplication"},
    "SCHEMA_EDUCATION": {"EducationalOrganization", "School", "CollegeOrUniversity", "Course"},
    "SCHEMA_NONPROFIT": {"NGO", "NonprofitType", "WorkersUnion"},
    "SCHEMA_HEALTH": {"MedicalOrganization", "Hospital", "Pharmacy", "MedicalClinic", "Physician"},
    "SCHEMA_ENTERTAINMENT": {"MovieTheater", "EventVenue", "MusicGroup", "VideoGame", "Event"},
}

# Words in the title, description and keywords. Several languages; each list is a regex alternation.
TEXT = {
    "TEXT_SHOP": r"shop|webshop|online store|butik|køb|kjøp|köp|kaufen|achat|acheter|tienda|winkel|fri fragt|gratis fragt|free shipping|versandkostenfrei|livraison gratuite|sale|udsalg|outlet",
    "TEXT_NEWS": r"nyheder|nyheter|uutiset|nachrichten|news|actualités|noticias|nieuws|avis|avisen|newspaper|zeitung|journal|magazine|magasin",
    "TEXT_BANK": r"bank|netbank|banking|lån|loan|kredit|credit card|kreditkort|payments?|betaling|invest",
    "TEXT_INSURANCE": r"forsikring|försäkring|insurance|versicherung|assurance|seguro|verzekering",
    "TEXT_TRAVEL": r"rejser|resor|reiser|travel|reisen|voyages|flights?|fly|hotel|hotels|ferie|vacation|holiday|tog|train",
    "TEXT_SOFTWARE": r"software|saas|platform|cloud|api|developers?|app|dns|hosting|webhotel|webhosting|domæner?|domains?|servers?|vps",
    "TEXT_TELECOM": r"mobilabonnement|mobil|bredbånd|bredband|broadband|fiber|telecom|telekom|mobile plans?|sim",
    "TEXT_UTILITY": r"elselskab|strøm|electricity|energy|energi|fjernvarme|district heating|vandværk|water supply|gas",
    "TEXT_NONPROFIT": r"forening|fagforening|union|association|charity|velgørenhed|nonprofit|non-profit|foundation|fond",
    "TEXT_EDUCATION": r"university|universitet|school|skole|skola|education|uddannelse|course|kursus",
    "TEXT_HEALTH": r"hospital|sygehus|clinic|klinik|apotek|pharmacy|health|sundhed",
    "TEXT_ENTERTAINMENT": r"film|movies|series|games?|spil|concerts?|koncert|tickets|billetter|casino|betting",
}
TEXT = {k: re.compile(r"\b(" + v + r")\b", re.I) for k, v in TEXT.items()}

# What a site calls itself: phrases that name a business rather than a topic. In the title or description they are strong
# evidence (SAYS_*); in the running text only the clearly dominant one counts, and weakly (BODY_*).
SAYS = {
    "SHOP": r"webshop\w*|webbutik\w*|netbutik\w*|onlinebutik\w*|online ?shop(?:ping)?|online (?:\w+ )?stores?|e-?shop|fri fragt|gratis fragt|"
            r"free (?:shipping|delivery)|versandkostenfrei|gratis versand|livraison gratuite|envío gratis|dagligvarer|supermarked\w*|"
            r"supermarket|madmarked|stort udvalg af|kæmpe udvalg|great deals|outlet|forhandler af|hurtig levering|fast delivery|"
            r"designer brands|byggemarked|møbelhus|boghandel|tøj til|køb (?:\w+ ){0,3}online|shop (?:\w+ ){0,3}online",
    "MARKETPLACE": r"marketplace|markedsplads\w*|marktplatz|auktion(?:er|shus)?|auctions?|brugte biler|brugtbil\w*|used cars|kleinanzeigen|"
                   r"classifieds|køb og salg af brugt\w*|sammenlign(?:e)? priser|prissammenligning|compar(?:e|ing) prices|price comparison|"
                   r"second ?hand|genbrug",
    "NEWS": r"nyhedsmedi\w*|seneste nyt|seneste nyheder|breaking news|latest news|dagblad\w*|netavis\w*|newspaper|nyhedssite|tageszeitung|"
            r"nachrichten|lokalavis\w*|ugeavis\w*|magasinet|fagblad\w*|nyheder og|news and",
    "BANK": r"netbank\w*|sparekasse\w*|\w*bank(?:en)? a/s|realkredit\w*|boligfinansiering|forbrugslån|låne penge|money transfer|"
            r"online banking|savings bank|payment solutions?|betalingsløsning\w*|aktiehandel|brokerage|trading platform|kreditkort|inkasso|"
            r"kreditvurdering|bank|way to bank|neobank|debit cards?|virtual cards?|international account|multi-currency|"
            r"currency exchange|exchange rates?|send money|money transfers?|valutaveksling|valutakurs\w*|money internationally",
    "INSURANCE": r"forsikring(?:er|sselskab)?|sygeforsikring\w*|bilforsikring\w*|insurance|versicherung\w*|pensionsselskab\w*|"
                 r"pensionskasse\w*|pension",
    "AUTHORITY": r"\w*kommune|municipality|ministeriet|\w+ministerium|ministry of|styrelsen|\w*styrelse|region (?:hovedstaden|sjælland|syddanmark|"
                 r"midtjylland|nordjylland)|government|offentlige? myndighed\w*|embassy|ambassade|digital post",
    "UTILITY": r"elselskab\w*|\w*elnet|netselskab\w*|\w*forsyning\w*|fjernvarme\w*|vandværk\w*|electricity|renovation|affald\w*|strøm og|grøn strøm|energiselskab\w*|"
               r"benzin|diesel|ladestander\w*|elbilopladning|energi til",
    "TELECOM": r"mobilabonnement\w*|bredbånd\w*|broadband|fibernet|fiberbredbånd|teleselskab\w*|telefoni|mobile network|mobilnetværk",
    "TRAVEL": r"flybillet\w*|billige fly\w*|rejsebureau\w*|rejser til|charterrejser|hotels?|hoteller|resort|vacation rentals|ferieboliger|"
              r"feriehus\w*|sommerhusudlejning|sommerhuse|car rental|biludlejning|billeje|lej en trailer|airlines?|flights|togbillet\w*|bus, tog|"
              r"færge\w*|hurtigfærge\w*|travel agency|parkering|parking|lufthavn\w*|airport|campingplads\w*|taxa|taxi|train tickets?",
    "SOFTWARE": r"software\w*|saas|\w*hosting|webhotel\w*|domænenavn\w*|domain names?|cloud (?:services|platform|computing)|it-partner\w*|"
                r"it-løsning\w*|it-sikkerhed|lønsystem\w*|regnskabsprogram\w*|accounting program|medlemssystem\w*|bookingsystem\w*|"
                r"booking system|crm|erp|developer platform|for developers|scheduling tool|læringsplatform|webbureau\w*|"
                r"(?:hr|recruitment)[ -](?:platform|system)|project management|password manager|vpn|antivirus|app(?:en)? til|apps? for (?:ios|android|web)|web application",
    "SOCIAL": r"social network|sociale? medie\w*|social media platform|online community|dating\w*|find friends|mød nye mennesker|netdating",
    "NONPROFIT": r"fagforening\w*|a-kasse\w*|fagforbund|trade union|velgørenhed\w*|charity|non-?profit|ngo|interesseorganisation\w*|"
                 r"medlemsorganisation\w*|grundejerforening\w*|brancheorganisation\w*|patientforening\w*|ejerforening\w*|frivillig\w*|"
                 r"menighed\w*|sogn|kirker?|church",
    "EDUCATION": r"university|universitet\w*|folkeskole\w*|\w+skolen?|gymnasium|gymnasiet|daginstitution\w*|børnehave\w*|vuggestue\w*|sprogcenter|"
                 r"uddannelser|online courses|onlinekurs\w*|kurser i|e-?learning|aftenskole\w*|køreskole\w*|kindergarten",
    "HEALTH": r"apotek\w*|pharmacy|tandlæge\w*|tandklinik\w*|dentist|lægehus\w*|lægeklinik\w*|lægerne|hospital\w*|sygehus\w*|fysioterapi\w*|"
              r"kiropraktor\w*|psykolog\w*|dyrlæge\w*|dyreklinik\w*|privathospital\w*|øjenlæge\w*|sundhedsklinik\w*|clinic",
    "ENTERTAINMENT": r"streamingtjeneste\w*|streaming service|livestreaming|podcasts?|biograf\w*|cinema|movies|koncerter|concerts|festival\w*|billetter til|event tickets|"
                     r"video games?|online games|free games|computerspil|play games|casino\w*|betting|lotteri\w*|internet radio|teater\w*|multiplayer",
    "LOGISTICS": r"pakkeshop\w*|pakkelevering\w*|parcel (?:delivery|shops?|service)|parcels?|postal service|fragtfirma\w*|freight|logistik\w*|logistics|"
                 r"spedition\w*|courier|send (?:en )?pakke\w*|track (?:and|&) trace|transportfirma\w*|flyttefirma\w*",
    "REALESTATE": r"ejendomsmægler\w*|boligmægler\w*|estate agents?|real estate|immobilien\w*|lejebolig\w*|lejligheder|boligselskab\w*|"
                  r"boligforening\w*|andelsbolig\w*|boliger til salg|ejendomsadministration\w*|boligportal\w*|boligudlejning|"
                  r"property management|homes for sale|køb og salg af bolig|din bolig|boligsøgning|boligorganisation\w*",
    "FOOD": r"restaurant\w*|pizza\w*|pizzeria\w*|sushi\w*|takeaway|take away|caf[eé]er?|caf[eé]|bageri\w*|bakery|burgers?|bistro|smørrebrød\w*|"
            r"book (?:et )?bord|food delivery|catering|mad ud af huset|måltidskasse\w*|steakhouse|kaffebar\w*|grill\w*",
    "LEISURE": r"forlystelse\w*|amusement park|theme park|sommerland|zoo|zoologisk\w*|akvarium|museum\w*|museet|fitness\w*|gym|træningscenter|"
               r"motionscenter|idrætsforening\w*|sportsklub\w*|fodboldklub\w*|golfklub\w*|håndboldklub\w*|tennisklub\w*|karate\w*|svømmehal\w*|"
               r"bowling|legeland|badeland|vandland|trampolin\w*|escape ?room|paintball|gokart|shoppingcenter|indkøbscenter|shopping mall|"
               r"spejder\w*|kulturhus\w*|rideskole\w*|football club",
    "INDUSTRY": r"manufactur\w+|producent af|fabrikant\w*|byggefirma\w*|typehus\w*|nybyggeri|entreprenør\w*|tømrer\w*|murer\w*|construction|"
                r"engineering|rådgivende ingeniør\w*|automobile|bilforhandler\w*|personbiler|erhvervsbiler|bryggeri\w*|brewery|hersteller|"
                r"semiconductor|industrial|vinduer og døre|prøvetur|grossist\w*|wholesaler?",
    "SERVICES": r"advokat\w*|law firm|revisor\w*|revision|revisionsfirma\w*|bogføring\w*|rengøring|rengøringshjælp|rengøringsfirma\w*|rengøringsselskab\w*|frisør\w*|autoværksted\w*|"
                r"bilværksted\w*|mekaniker\w*|rekruttering\w*|vikarbureau\w*|recruitment|jobportal\w*|ledige job|find job|job search|"
                r"konsulent\w*|consulting|vvs\w*|elektriker\w*|malerfirma\w*|håndværker\w*|skønhedsklinik\w*|massage|bedemand\w*|reklamebureau\w*|"
                r"marketingbureau\w*|marketing agency|bilvask\w*|sikkerhedsfirma\w*|security services|fotograf\w*|trykkeri\w*|anlægsgartner\w*",
}
SAYS = {k: re.compile(r"(?<![\w-])(" + v + r")(?![\w-])", re.I) for k, v in SAYS.items()}

# Software sold to a trade ("ordering system for restaurants") is software, not the trade.
TOOL_FOR = re.compile(r"(?:\w*system|\w*software|platform|solutions?|as a service|\w*løsning(?:er)?|app)\s(?:\w+\s){0,2}?(?:for|til)\s", re.I)
# Words too common in descriptions to name the business there; in the title they still do.
WEAK = {"bank", "pension", "restaurant", "restauranter", "restaurants", "hotel", "hotels", "hoteller", "government", "parking", "parkering",
        "insurance", "logistics", "logistik", "engineering", "construction", "museum", "software", "grill", "podcast", "podcasts",
        "movies", "sogn", "second hand", "secondhand", "genbrug", "consulting", "clinic", "gym", "fitness"}

# Pages that a bot check, a login wall or an empty host shows instead of the site: nothing on them describes the company.
WALL = re.compile(r"^\s*(just a moment|checking your browser|attention required|access denied|security check|error|403 forbidden|"
                  r"404|not found|are you a robot|robot check|pardon our interruption|request blocked|one moment|vercel security|"
                  r"un momento|bad gateway|service unavailable|index of /|welcome to nginx|apache2|default web site page|"
                  r"domain (?:is )?for sale|.{0,60}(?:is for sale|er til salg!?$|domain parking|parked domain|hosted (?:by|af)))", re.I)
ABOUT = re.compile(r"(?:^|/)(?:om|om-os|om-\w+|about|about-us|aboutus|about-\w+|ueber-uns|über-uns|uber-uns|om-oss|who-we-are|company|"
                   r"qui-sommes-nous|a-propos|over-ons|quienes-somos|virksomheden|hvem-er-vi)(?:\.\w+)?/?$", re.I)

CART = re.compile(r"/(cart|basket|kurv|indkoebskurv|indkøbskurv|checkout|kassen|warenkorb|panier|carrito|winkelwagen|"
                  r"varukorg|handlekurv|ostoskori)\b|minicart|add-to-cart|add_to_cart", re.I)
PRICE = re.compile(r"(?:\b(?:kr|dkk|sek|nok|eur|usd|gbp|chf)\.?\s?|[€$£]\s?)\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{1,2})?"
                   r"|\d{1,3}(?:[.,\s]\d{3})*(?:[.,]\d{2}|,-)\s?(?:kr\b|dkk\b|sek\b|nok\b|€|eur\b)", re.I)
# Selling subscriptions (telecom, energy, streaming, software) rather than goods.
# A price per month ("199 kr./md.", "€9.99/month", "49 kr. pr. måned"): what telecoms, energy companies, streaming and
# software sell. Bare words like "abonnement" are not used, because every shop offers a newsletter "subscription".
SUBSCRIPTION = re.compile(r"(?:\d[\d.,]*\s?(?:kr\.?|dkk|sek|nok|eur|€|\$|£|,-)\s?|\b)"
                          r"(?:/\s?|pr\.?\s?|per\s|par\s|pro\s|a\s)(?:md\b\.?|mdr\b\.?|måned|mo\b|month|mnd\b|mån\b|mois|monat|maand)", re.I)
BYLINE = re.compile(r"byline|author|skribent|journalist", re.I)


class Page(html.parser.HTMLParser):
    """What analyse() needs from a page, without keeping the page."""
    HIDDEN = {"script", "style", "noscript", "template"}

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.title, self.lang, self.metas, self.links, self.names, self.parts, self.ld = "", "", [], [], [], [], []
        self.articles = self.bylines = 0
        self._title, self._ld, self._hidden, self._size = None, None, 0, 0
        try:
            self.feed(text)
            self.close()
        except (AssertionError, ValueError):
            pass                        # broken markup: what was read so far counts
        self.text = re.sub(r"\s+", " ", " ".join(self.parts)).strip()

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if len(self.names) < 5000:
            self.names.append(a.get("class", "") + " " + a.get("id", ""))
        if tag in self.HIDDEN:
            self._hidden += 1
            if tag == "script" and "ld+json" in a.get("type", "").lower():
                self._ld = []
        elif tag == "title" and not self.title and self._title is None:
            self._title = []
        elif tag == "html":
            self.lang = a.get("lang", "")[:10]
        elif tag == "meta":
            self.metas.append((a.get("name", "").lower(), a.get("property", ""), a.get("content", "")))
        elif tag == "a" and "href" in a and len(self.links) < 3000:
            self.links.append(a["href"])
        self.articles += tag == "article"
        self.bylines += (tag == "time" and bool(a.get("datetime"))) + ("author" in a.get("rel", "").split())

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in self.HIDDEN:
            self._hidden -= 1

    def handle_endtag(self, tag):
        if tag in self.HIDDEN and self._hidden:
            self._hidden -= 1
            if tag == "script" and self._ld is not None:
                self.ld.append("".join(self._ld))
                self._ld = None
        elif tag == "title" and self._title is not None and not self.title:
            self.title = re.sub(r"\s+", " ", "".join(self._title)).strip()

    def handle_data(self, data):
        if self._ld is not None:
            self._ld.append(data)
        elif not self._hidden:
            if self._title is not None and not self.title:
                self._title.append(data)
            if self._size < 400_000:
                self.parts.append(data)
                self._size += len(data)

    def meta(self, name=None, prop=None):
        return [c for n, p, c in self.metas if c and ((name and re.fullmatch(name, n)) or (prop and re.fullmatch(prop, p)))]


def types_in(page):
    """schema.org types named anywhere in the page's JSON-LD blocks, and the name an organization gives itself."""
    found, name, todo = set(), "", []
    for block in page.ld:
        try:
            todo.append(json.loads(block))
        except (ValueError, RecursionError):
            continue
    while todo:
        x = todo.pop(0)
        if isinstance(x, list):
            todo += x
        elif isinstance(x, dict):
            t = x.get("@type")
            mine = {str(v).rsplit("/", 1)[-1] for v in (t if isinstance(t, list) else [t]) if v}
            found |= mine
            if mine & {"Organization", "Corporation", "OnlineStore", "NewsMediaOrganization", "LocalBusiness"} and not name:
                n = x.get("legalName") or x.get("name")
                name = n.strip() if isinstance(n, str) and 1 < len(n) < 150 else ""
            todo += x.values()
    return found, name


def allowed(base, path="/"):
    try:
        _, status, _, body = request(base + "/robots.txt", timeout=10, limit=300_000)
        if status >= 400:
            return True
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(body.decode("utf-8", "replace").splitlines())
        return rp.can_fetch(USER_AGENT, base + path)
    except Exception:
        return True


def read_page(url):
    """(final url, html) of one page. Raises when it is not a readable web page."""
    url, status, headers, body = request(url, headers={"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                                                       "Accept-Language": "en,*;q=0.5"})
    if status >= 400:
        raise Refused(f"HTTP {status}")
    if "html" not in headers.get("content-type", ""):
        raise Refused(f"not a web page ({headers.get('content-type', '')[:40]})")
    charset = headers.get_content_charset()
    if not charset:
        m = re.search(rb"<meta[^>]{0,200}charset=[\"' ]?([a-zA-Z0-9_-]+)", body[:4000], re.I)
        charset = m.group(1).decode() if m else "utf-8"
    try:
        return url, body.decode(charset, "replace")
    except LookupError:
        return url, body.decode("utf-8", "replace")


def homepage(domain):
    """The homepage as (final url, html), trying the bare domain, then www, then plain http for sites without working
    https. Raises on failure."""
    last = None
    for base in (f"https://{domain}", f"https://www.{domain}", f"http://{domain}", f"http://www.{domain}"):
        if base.startswith("http:") and isinstance(last, Refused):
            break
        if not allowed(base):
            raise PermissionError("robots.txt does not allow it")
        try:
            return read_page(base + "/")
        except Exception as e:
            last = e
    raise last


def about_text(url, page):
    """The text of the site's own "About us" page if the homepage links to one, or an empty string."""
    here = registrable(urllib.parse.urlsplit(url).hostname)
    for href in page.links:
        try:
            u = urllib.parse.urlsplit(urllib.parse.urljoin(url, href.strip()))
            if u.scheme in ("http", "https") and registrable(u.hostname) == here and ABOUT.search(urllib.parse.unquote(u.path)):
                if not allowed(f"{u.scheme}://{u.netloc}", u.path):
                    return ""
                return Page(read_page(urllib.parse.urlunsplit(u._replace(fragment="")))[1]).text[:60_000]
        except Exception:
            return ""
    return ""


def says(title, desc, body):
    """-> evidence from what the site calls itself."""
    ev = []
    for kind, rx in SAYS.items():
        in_title = {m.group(1).lower() for m in rx.finditer(title)}
        in_desc = {m.group(1).lower() for m in rx.finditer(desc)} - in_title
        if in_title or in_desc:
            strength = 1.0 if in_title else 0.4 if in_desc <= WEAK else 0.75 if len(in_desc) == 1 else 0.9
            ev.append((f"SAYS_{kind}", strength, sorted(in_title | in_desc)))
    tool = TOOL_FOR.search(title + " . " + desc + " ")
    if tool:
        ev.append(("SAYS_TOOL", 1.0, [tool.group(0).strip()]))
    counts = sorted(((len(rx.findall(body)), kind) for kind, rx in SAYS.items()), reverse=True)
    (n, kind), (second, _) = counts[0], counts[1]
    if n >= 4 and n >= 2 * second:
        ev.append((f"BODY_{kind}", min(1.0, n / 10), [f"{n} mentions"]))
    return ev


def analyse(page, about=""):
    """-> (evidence [(rule, strength, words)], the organization's name)"""
    if WALL.search(page.title):
        raise Refused(f"not the real page: {page.title[:80]}")
    found, name = types_in(page)
    ev = [(rule, 1.0, sorted(found & names)) for rule, names in SCHEMA.items() if found & names]
    og = next(iter(page.meta(prop="og:type")), "").lower()
    if og.startswith("product"):
        ev.append(("OG_PRODUCT", 1.0, [og]))
    elif og == "article":
        ev.append(("OG_ARTICLE", 1.0, [og]))

    # Behaviour
    names = " ".join(page.names)
    if CART.search(" ".join(page.links)) or CART.search(names):
        ev.append(("SITE_CART", 1.0, ["basket"]))
    prices, subs = len(PRICE.findall(page.text[:300_000])), len(SUBSCRIPTION.findall(page.text[:300_000]))
    if prices >= 5:
        ev.append(("SITE_PRICES", min(1.0, prices / 20), [f"{prices} prices"]))
    if subs >= 3:
        ev.append(("SITE_SUBSCRIPTION", min(1.0, subs / 6), [f"{subs} monthly prices"]))
    bylines = page.bylines + len(page.meta(prop="article:published_time")) + len(BYLINE.findall(names))
    if page.articles >= 3 and bylines >= 3:
        ev.append(("SITE_BYLINES", min(1.0, bylines / 10), [f"{page.articles} articles"]))

    # Words in title, description and keywords
    head = " ".join([page.title, *page.meta("description|keywords", "og:(?:title|description|site_name)")])[:3000]
    for rule, rx in TEXT.items():
        words = {w.lower() for w in rx.findall(head)}
        if words:
            ev.append((rule, min(1.0, 0.5 + 0.25 * len(words)), sorted(words)))
    # What the site calls itself. The company name is part of the title, so names like "Nordjysk Bank" count too.
    desc = " ".join(page.meta("description"))[:1000] + " " + " ".join(page.meta(prop="og:description"))[:1000]
    ev += says(page.title[:300], desc, page.text[:60_000] + " " + about)

    # Combined signs, judged after the words are known.
    rules = {e[0] for e in ev}
    industry = {r for r in rules if r.startswith("TEXT_") and r not in ("TEXT_SHOP", "TEXT_SOFTWARE")}
    industry |= {r for r in rules if r.startswith("SAYS_") and r not in ("SAYS_SHOP", "SAYS_INDUSTRY")}
    if subs >= 3 and "TEXT_TELECOM" in rules:
        ev.append(("PLANS_TELECOM", 1.0, [f"{subs} monthly prices"]))
    if subs >= 3 and "TEXT_UTILITY" in rules:
        ev.append(("PLANS_UTILITY", 1.0, [f"{subs} monthly prices"]))
    if subs == 0 and "SITE_CART" in rules and not industry and ("TEXT_SHOP" in rules or prices >= 5):
        # A basket, shop words or prices, no monthly prices and no other industry: the site sells goods.
        ev.append(("SITE_GOODS", 1.0, ["basket and prices"]))
    elif "SITE_CART" in rules and rules & {"SAYS_SHOP", "SCHEMA_STORE"} and not rules & {
            "SAYS_FOOD", "SAYS_TRAVEL", "SAYS_REALESTATE", "SAYS_TELECOM", "SAYS_UTILITY", "SAYS_INSURANCE", "SAYS_BANK"}:
        # A shop that names what it sells: medicine, sports gear, games, tools.
        ev.append(("SHOP_OF", 1.0, ["basket and shop words"]))
    return ev, name


# ---------------------------------------------------------------- Wikidata

ENDPOINT = "https://query.wikidata.org/sparql"
# English labels of industries (P452), kinds of organization (P31) and the item's one-line description, matched as
# words. The first match wins per label, so specific kinds come before general ones.
MAP = [
    ("WIKIDATA_ENTERTAINMENT", r"video games?(?: \w+)?|game (?:developer|publisher|studio)"),
    ("WIKIDATA_MARKETPLACE", r"online marketplace|marketplace|classified advertising|classifieds|auction house|online auction|"
                             r"price comparison"),
    ("WIKIDATA_SOCIAL", r"social network|social media|social networking|online community|dating"),
    ("WIKIDATA_REALESTATE", r"real estate|estate agen(?:t|cy|ts)|property management|housing association|housing cooperative"),
    ("WIKIDATA_FOOD", r"restaurants?|caf[eé]s?|coffee shops?|coffeehouse|bakery|pizzeria|fast[ -]food|food delivery|"
                      r"online food ordering|takeaway|food service|catering"),
    ("WIKIDATA_LOGISTICS", r"postal services?|package delivery|parcel delivery|delivery company|courier|logistics|freight|"
                           r"mail carrier|parcel"),
    ("WIKIDATA_LEISURE", r"amusement parks?|theme park|water park|safari park|zoo|aquarium|museum|fitness|gym|"
                         r"sports? (?:club|association|centre|center|federation)|football club|shopping (?:cent(?:er|re)|mall)"),
    ("WIKIDATA_NONPROFIT", r"trade union|labou?r union|non-profit|nonprofit|charity|charitable|patient organi[sz]ation|"
                           r"political party|humanitarian|voluntary association"),
    ("WIKIDATA_AUTHORITY", r"government|ministry|municipality|public body|public agency|"
                           r"public administration|police|tax agency|agency of denmark|region of denmark|embassy|danish authority"),
    ("WIKIDATA_INSURANCE", r"insurance|insurer|pension fund|pension"),
    ("WIKIDATA_BANK", r"banks?|banking|financial services|financial technology|payments?|payment system|fintech|"
                      r"credit card|investment|stock exchange|money transfer|brokerage|mortgage|neobank|challenger bank|"
                      r"digital bank|finance|currency exchange|remittance|credit institution"),
    ("WIKIDATA_NEWS", r"newspaper|news agency|news media|news website|broadcaster|television|radio station|magazine|news|"
                      r"mass media|publishing|publisher|publishing house|web portal"),
    ("WIKIDATA_TELECOM", r"telecommunications?|mobile network operator|mobile virtual network operator|internet service provider|"
                         r"telecom"),
    ("WIKIDATA_UTILITY", r"electric utility|public utility|utility|electricity|energy company|energy industry|water supply|"
                         r"district heating|natural gas|petroleum|oil company|filling station"),
    ("WIKIDATA_TRAVEL", r"airlines?|airport|ridesharing|ride-hailing|travel|hotels?|resort|railway|tourism|public transport|transit district|ferry|"
                        r"shipping line|car rental|vehicle rental|toll collection|parking|bus company|lodging"),
    ("WIKIDATA_ENTERTAINMENT", r"video games?|streaming|film|music|entertainment|gambling|lottery|betting|cinema|"
                               r"movie theater|ticketing|ticket sales"),
    ("WIKIDATA_EDUCATION", r"university|school|education|college|library|e-learning"),
    ("WIKIDATA_HEALTH", r"hospital|health care|healthcare|pharmacy|pharmaceutical|health service"),
    ("WIKIDATA_SHOP", r"retail|retailer|e-commerce|online shop|department store|supermarket|chain store|stores?|"
                      r"bookstore|bookseller|book seller|optician|fashion|clothing|furniture|grocery"),
    ("WIKIDATA_SOFTWARE", r"software|internet|technology (?:company|corporation|megacorporation|conglomerate)|cloud computing|web service|information technology|"
                          r"website|search engine|domain name registrar|domain name registry|web hosting|password manager|"
                          r"virtual private network|mobile app|country-code|online service|online platform|"
                          r"artificial intelligence"),
    ("WIKIDATA_INDUSTRY", r"automotive|automobile manufacturer|car brand|manufactur\w+|semiconductor|consumer electronics|"
                          r"electronics industry|construction|engineering|textile|pulp and paper|forestry|food industry|"
                          r"brewery|coffee production|steel|chemical industry|machine industry|wholesale|toy industry"),
    ("WIKIDATA_SERVICES", r"security company|consulting|consultancy|law firm|accounting|auditing|employment agency|recruitment|"
                          r"employment website|job board|car wash|cleaning|facility management|advertising agency|marketing agency|hairdress\w+"),
]
MAP = [(rule, re.compile(r"\b(" + rx + r")\b", re.I)) for rule, rx in MAP]

# Items that point at a company's website without being the company: products, shows, lists, teams.
NOT_A_COMPANY = re.compile(r"wikimedia|disambiguation|package|podcast|\bmodel\b|supercomputer|television series|television program|"
                           r"sports season|national .*team|award|\bsong\b|\balbum\b|scientific|\bfont\b|smartphone series|"
                           r"information list|safeguarding|programming language", re.I)

GENERIC = re.compile(r"website|web service|internet|technology|online|mobile app|software$", re.I)

# Two light queries instead of one heavy one: which items have these websites, then what those items are.
FIND = """SELECT ?site ?item ?links WHERE { VALUES ?site { %s } ?item wdt:P856 ?site ; wikibase:sitelinks ?links . }"""
SITES = """SELECT ?site ?item ?links WHERE { VALUES ?item { %s } ?item wdt:P856 ?site ; wikibase:sitelinks ?links . }"""
SEARCH = "https://www.wikidata.org/w/api.php"
PLACE = re.compile(r"\b(?:town|city|village|municipality|county|commune|island|river|settlement|capital|region|country|"
                   r"family name|given name|human|person)\b", re.I)
DETAILS = """
SELECT ?item ?itemLabel ?desc ?ind ?inst WHERE {
  VALUES ?item { %s }
  OPTIONAL { ?item rdfs:label ?itemLabel FILTER(lang(?itemLabel) = "en") }
  OPTIONAL { ?item schema:description ?desc FILTER(lang(?desc) = "en") }
  { OPTIONAL { ?item wdt:P452 ?i . ?i rdfs:label ?ind FILTER(lang(?ind) = "en") } }
  UNION { ?item wdt:P31 ?t . ?t rdfs:label ?inst FILTER(lang(?inst) = "en") }
}
"""
PATHS = ("", "/", "/en", "/en/", "/us", "/us/")
CC_TLD = re.compile(r"^([a-z0-9-]{4,})\.(?:[a-z]{2}|com\.[a-z]{2}|co\.[a-z]{2})$")
MAILER = re.compile(r"^([a-z0-9]{3,}?)-?(?:e?mails?|mailing|mailer|news|newsletter|nyhedsbrev)\.(com|net|org|[a-z]{2})$")


def variants(domain):
    for host in (domain, "www." + domain):
        for path in PATHS:
            yield f"<https://{host}{path}>"
        yield f"<http://{host}>"
        yield f"<http://{host}/>"
    yield f"<https://www2.{domain}>"
    yield f"<https://www2.{domain}/>"


def host_of(url):
    h = re.sub(r"^https?://", "", url).split("/", 1)[0].lower()
    return re.sub(r"^www2?\.", "", h)


def relatives(domain):
    """Other domains the same company probably uses: example.dk -> example.com, example-emails.com -> example.com."""
    out = []
    m = MAILER.match(domain)
    if m:
        out.append(f"{m.group(1)}.{m.group(2)}")
    m = CC_TLD.match(domain) or re.match(r"^([a-z0-9-]{4,})\.email$", domain)
    if m:
        out.append(m.group(1) + ".com")
    return out


def squash(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def classify(item):
    """One Wikidata item -> evidence. A label and the description agreeing counts more than either alone."""
    strength, why = {}, {}
    for text, is_desc in [(x, False) for x in item["inds"] + item["insts"]] + [(item["desc"], True)]:
        for rule, rx in MAP:
            if text and rx.search(text):
                if is_desc:
                    strength[rule] = strength[rule] + 0.4 if rule in strength else 0.8
                else:
                    strength[rule] = max(strength.get(rule, 0), 1.0)
                why.setdefault(rule, text)
                break
    # One main business: what both a label and the description say. Side activities (a bank that also sells some insurance)
    # and labels that fit any web company ("website", "technology company") count less next to a real answer.
    if len(strength) > 1 and "WIKIDATA_SOFTWARE" in strength and GENERIC.search(why["WIKIDATA_SOFTWARE"]):
        strength["WIKIDATA_SOFTWARE"] *= 0.4
    main = max(strength.values(), default=0)
    return [(rule, round(v if v == main else v * 0.5, 2), [why[rule]]) for rule, v in strength.items()]


def ask(query, tries=4):
    """The query service is shared and often busy: wait as long as it asks, then try again."""
    for n in range(1, tries + 1):
        status, after = 503, ""
        try:
            _, status, headers, body = request(ENDPOINT, "POST", urllib.parse.urlencode({"query": query}), {
                "Accept": "application/sparql-results+json", "Content-Type": "application/x-www-form-urlencoded"}, timeout=60, limit=20_000_000)
            after = headers.get("retry-after", "")
        except (OSError, http.client.HTTPException):
            pass
        if status == 200:
            return [{k: v["value"] for k, v in b.items()} for b in json.loads(body)["results"]["bindings"]]
        if n == tries or status not in (429, 500, 502, 503, 504):
            raise RuntimeError(f"Wikidata answered {status}")
        time.sleep(min(120, int(after) if after.isdigit() else 15 * n))


def query(domains):
    """-> {domain: [items]}, the best known item first. At most six items per domain are looked at."""
    sites = {}
    for b in ask(FIND % " ".join(v for d in domains for v in variants(d))):
        d = host_of(b["site"])
        if d in domains:
            sites.setdefault(d, {})[b["item"].rsplit("/", 1)[-1]] = int(b["links"])
    return details(sites)


def details(sites):
    """{domain: {item id: number of sitelinks}} -> {domain: [items]}, without items that are not organizations."""
    top = {d: sorted(found, key=lambda i: (-found[i], i))[:6] for d, found in sites.items()}
    wanted = sorted({i for ids in top.values() for i in ids})
    items = {}
    for b in ask(DETAILS % " ".join("wd:" + i for i in wanted)) if wanted else []:
        qid = b["item"].rsplit("/", 1)[-1]
        it = items.setdefault(qid, {"name": b.get("itemLabel", ""), "desc": b.get("desc", ""), "inds": [], "insts": []})
        for key, part in (("inds", "ind"), ("insts", "inst")):
            if b.get(part) and b[part] not in it[key]:
                it[key].append(b[part])
    out = {d: [items[i] for i in ids if i in items and not NOT_A_COMPANY.search("|".join(items[i]["insts"] + [items[i]["desc"]]))]
           for d, ids in top.items()}
    return {d: keep for d, keep in out.items() if keep}


def by_company(domains):
    """Companies listed under another of their addresses: example.dk -> Example, whose website is example.de. The item
    counts only when its own website carries the same name as the domain."""
    found = {}
    for d in sorted(domains):
        name = d.split(".", 1)[0]
        if len(name) < 4:
            continue
        _, status, _, body = request(SEARCH + "?" + urllib.parse.urlencode({
            "action": "wbsearchentities", "search": name, "language": "en", "type": "item", "limit": 7, "format": "json"}), timeout=20)
        if status == 429:
            break           # busy: the rest waits for the next check
        if status != 200:
            raise RuntimeError(f"Wikidata answered {status}")
        for hit in json.loads(body).get("search", []):
            found.setdefault(hit["id"], set()).add(d)
    sites = {}
    for b in ask(SITES % " ".join("wd:" + i for i in sorted(found))) if found else []:
        qid, links = b["item"].rsplit("/", 1)[-1], int(b["links"])
        home = registrable(host_of(b["site"])) or ""
        for d in found[qid]:
            if links >= 3 and squash(home.split(".", 1)[0]) == squash(d.split(".", 1)[0]):
                sites.setdefault(d, {})[qid] = links
    return {d: keep for d, items in details(sites).items()
            if (keep := [i for i in items if not PLACE.search("|".join(i["insts"] + [i["desc"]]))])}


def wikidata(domains):
    """-> {domain: (evidence [(rule, strength, words)], name, whether it was found by another of its addresses)}"""
    direct = query(domains)
    related = {d: relatives(d) for d in domains if d not in direct}
    extra = {r for rs in related.values() for r in rs}
    more = query(extra) if extra else {}
    named = by_company({d for d in related if not any(r in more for r in related[d])})
    out = {}
    for d in domains:
        items = direct.get(d)
        via = not items
        if via:     # a relative counts only when the company's name is the domain's name, and then for less
            items = next((same for r in related[d] if r in more
                          and (same := [i for i in more[r] if squash(i["name"]) == squash(r.split(".", 1)[0])])), named.get(d))
        if items:
            # The best known item with a recognisable business decides; the rest are often products or branches.
            best, ev = next(((i, e) for i in items if (e := classify(i))), (items[0], []))
            out[d] = ([(rule, round(v * 0.7, 2) if via else v, words) for rule, v, words in ev], best["name"], via)
    return out


# ---------------------------------------------------------------- Wikipedia

WIKIPEDIA = "https://en.wikipedia.org/w/api.php"
# Words in the opening of an article that say it is about a business or an organization, not a place, a person or a thing.
ORGANIZATION = re.compile(r"\b(company|corporation|conglomerate|multinational|firm|business|brand|retailer|chain|bank|insurer|"
                          r"operator|provider|publisher|developer|manufacturer|newspaper|broadcaster|airline|agency|authority|"
                          r"organi[sz]ation|association|union|foundation|charity|institution|university|website|platform|"
                          r"service|server|site|portal|network|studio|store|shop|club|marketplace|subsidiary|division|"
                          r"cooperative|founded|headquartered)\b", re.I)
FIRST = re.compile(r"(?<=[a-z0-9)\]])\.\s+(?=[A-Z])")      # the end of a sentence, not of "Inc." in "NetEase, Inc. (..."
SUFFIX = re.compile(r"\s*\(.*?\)|,?\s+(?:inc|ltd|plc|llc|a/s|as|aps|ab|asa|gmbh|ag|sa|nv|bv|oy|group|holding|corporation|corp|company|co)\.?$", re.I)


def wiki(params, tries=4):
    """One question at a time, at most about one a second, waiting as long as Wikipedia asks when it is busy."""
    global _last
    for n in range(1, tries + 1):
        with _pace:
            time.sleep(max(0.0, _last + 1.0 - time.monotonic()))
            _last = time.monotonic()
        _, status, headers, body = request(WIKIPEDIA + "?" + urllib.parse.urlencode(
            {**params, "format": "json", "formatversion": 2, "maxlag": 5}), timeout=20)
        if status == 200 and b'"maxlag"' not in body[:200]:
            return json.loads(body)
        if n == tries or status not in (200, 429, 500, 502, 503, 504):
            raise RuntimeError(f"Wikipedia answered {status}")
        after = headers.get("retry-after", "")
        time.sleep(min(120, int(after) if after.isdigit() else 10 * n))


_pace, _last = threading.Lock(), 0.0


def same_name(title, domain):
    """NetEase for netease.com, Chess.com for chess.com, Sony for sony-europe.com; not Bulk for bulk.com's article on bulk."""
    t, label = squash(SUFFIX.sub("", title)), squash(domain.split(".", 1)[0])
    whole = squash(domain)
    return len(t) >= 4 and (t in (label, whole) or (label.startswith(t) and len(t) >= 0.5 * len(label)))


VERBS = {"store", "stores", "stock exchange", "investment"}      # "listed on the stock exchange" is not a bank


def read_wiki(text):
    """The opening of an article -> evidence. What the first sentence calls it counts most; the rest of the opening less."""
    parts = FIRST.split(text, maxsplit=1)
    first, rest = parts[0], parts[1][:800] if len(parts) > 1 else ""
    ev, seen = [], set()
    for text, strength in ((first, 1.0), (rest, 0.5)):
        # Words that are labels in Wikidata but mean something else in running text ("lets users store files") are left out.
        hits = sorted((m.start(), rule, m.group(1)) for rule, rx in MAP
                      for m in [next((m for m in rx.finditer(text) if m.group(1).lower() not in VERBS), None)] if m)
        for n, (_, rule, word) in enumerate(hits):
            if rule not in seen:
                seen.add(rule)
                ev.append((rule.replace("WIKIDATA_", "WIKIPEDIA_"), round(strength * (1.0 if n == 0 else 0.6), 2), [word.lower()]))
    # "An internet company" says little about what it sends; alone it is not enough to decide.
    ev = [(r, round(v * 0.4, 2), w) if r == "WIKIPEDIA_SOFTWARE" and GENERIC.search(w[0]) else (r, v, w) for r, v, w in ev]
    return ev


def wikipedia(domain):
    """-> (evidence, article title) from the English Wikipedia article about the business behind the domain, if there is one:
    an article whose title is the domain's name and that either mentions the domain or opens like an article on a business."""
    found = wiki({"action": "query", "list": "search", "srsearch": f'"{domain}"', "srlimit": 8, "srnamespace": 0, "srinfo": "", "srprop": ""})
    mention = {h["title"] for h in found.get("query", {}).get("search", [])}
    guesses = [t for t in mention if same_name(t, domain)]
    if not guesses:
        return [], ""
    pages = wiki({"action": "query", "titles": "|".join(dict.fromkeys(guesses))[:300], "redirects": 1, "prop": "extracts|pageprops",
                  "exintro": 1, "explaintext": 1, "exsentences": 4, "ppprop": "disambiguation"}).get("query", {})
    back = {r["to"]: r["from"] for r in pages.get("redirects", [])}
    for page in pages.get("pages", []):
        title, text = page.get("title", ""), page.get("extract", "") or ""
        if page.get("missing") or "disambiguation" in page.get("pageprops", {}) or not text:
            continue
        # The article must mention the domain itself: a namesake elsewhere (Codan the Australian manufacturer for codan.dk)
        # is a different business.
        named = same_name(title, domain) or same_name(back.get(title, ""), domain)
        if named and title in mention and ORGANIZATION.search(FIRST.split(text, maxsplit=1)[0]):
            ev = read_wiki(text)
            if ev:
                return ev, SUFFIX.sub("", title)
    return [], ""


# ---------------------------------------------------------------- both together

def website(domain):
    """-> (evidence, name, error)"""
    try:
        url, text = homepage(domain)
        page = Page(text)
        return (*analyse(page, about_text(url, page)), "")
    except Exception as e:
        return [], "", f"{e or type(e).__name__}"[:200]


def encyclopedia(domain):
    """Wikipedia, or nothing when it cannot be asked now (it is tried again at the next lookup)."""
    try:
        return wikipedia(domain)
    except Exception as e:
        print(f"Wikipedia: {e}", file=sys.stderr, flush=True)
        return [], ""


def lookup(domains):
    """-> {domain: {"evidence": [[source, rule, strength, words]], "name", "error", "again": look again soon}}"""
    out = {}
    with ThreadPoolExecutor(PARALLEL) as pool:
        for i in range(0, len(domains), BATCH):
            part = domains[i:i + BATCH]
            sites = pool.map(website, part)
            try:
                known, busy = wikidata(set(part)), False
            except Exception as e:
                print(f"Wikidata: {e}", file=sys.stderr, flush=True)
                known, busy = {}, True
            articles = dict(zip(part, pool.map(encyclopedia, part)))
            for d, (site, name, error) in zip(part, sites):
                wd, wd_name, via = known.get(d, ([], "", False))
                wp, wp_name = articles[d]
                # What a relative domain is says little once the site itself has said what it is.
                if via and any(r.startswith(("SAYS_", "SCHEMA_")) and r != "SCHEMA_PRODUCT" for r, _, _ in site):
                    wd = [(r, round(v * 0.4, 2), w) for r, v, w in wd]
                out[d] = {"evidence": [("website", *e) for e in site] + [("wikidata", *e) for e in wd] + [("wikipedia", *e) for e in wp],
                          "name": wd_name or wp_name or name, "error": error, "again": busy}
    return out


if __name__ == "__main__":
    json.dump(lookup([d for d in json.load(sys.stdin) if registrable(d) == d]), sys.stdout)
