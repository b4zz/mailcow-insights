"""Languages. English is the language of the code: tr("Held since {day}", day=...) returns that sentence in the language
in use, from lang/<code>.json, and falls back to English when a translation is missing. The browser has its own files
(static/lang-<code>.json) and fetches only the one it needs. lang/check.py lists what is missing.

Which language is in use is set per request or email with use(); threads started by the app take it along (carry())."""
import contextvars
import json
import os
import re
from contextlib import contextmanager

LANGS = {"en": "English", "da": "Dansk", "de": "Deutsch"}
DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang")
_lang = contextvars.ContextVar("lang", default="en")
_words = {}
_patterns = {}
PLACE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def current():
    return _lang.get()


def pick(*wanted):
    """The first of these that is a language we have; takes codes such as "da-dk"."""
    return next((w[:2].lower() for w in wanted if w and w[:2].lower() in LANGS), "en")


def speak(lang):
    """Sets the language for the rest of this thread (a web request)."""
    _lang.set(lang if lang in LANGS else "en")


@contextmanager
def use(lang):
    was = _lang.set(lang if lang in LANGS else "en")
    try:
        yield
    finally:
        _lang.reset(was)


def carry(fn):
    """fn for another thread, with the language of this one."""
    return lambda *a, _c=contextvars.copy_context(), **k: _c.copy().run(fn, *a, **k)


def words(lang):
    if lang not in _words:
        try:
            with open(os.path.join(DIR, f"{lang}.json"), encoding="utf-8") as f:
                _words[lang] = json.load(f)
        except (OSError, ValueError) as e:
            if lang != "en":
                print(f"language {lang}: {e}", flush=True)
            _words[lang] = {}
    return _words[lang]


def tr(text, /, **values):
    """The text in the language in use. Spaces around it are kept; {name} is replaced by the values."""
    if not isinstance(text, str):
        return text
    if isinstance(text, Later):
        return tr(text.key, **{k: tr(v) if isinstance(v, Later) else v for k, v in text.values.items()})
    key, lang = text.strip(), _lang.get()
    if lang != "en" and key:
        text = text.replace(key, words(lang).get(key) or key)
    return PLACE.sub(lambda m: str(values.get(m.group(1), m.group(0))), text) if values else text


class Later(str):
    """An English text that remembers how it was made, for alerts: they are worked out once and then told to several
    people, each in their own language. tr() translates it; everything else sees the English sentence."""

    def __new__(cls, text, /, **values):
        self = super().__new__(cls, PLACE.sub(lambda m: str(values.get(m.group(1), m.group(0))), text))
        self.key, self.values = text, values
        return self


def pack(text):
    return [text.key, {k: pack(v) for k, v in text.values.items()}] if isinstance(text, Later) else text


def unpack(v):
    return Later(v[0], **{k: unpack(x) for k, x in v[1].items()}) if isinstance(v, list) else v


def mark(text):
    """Marks a text that is translated later, where it is used."""
    return text


def _deep(v):
    return tr(v) if isinstance(v, str) else tuple(map(_deep, v)) if isinstance(v, tuple) else Words(v) if type(v) is dict else v


class Words(dict):
    """A table of texts that answers in the language in use."""

    def __getitem__(self, k):
        return _deep(dict.__getitem__(self, k))

    def get(self, k, default=None):
        return self[k] if k in self else default

    def items(self):
        return [(k, self[k]) for k in self]

    def values(self):
        return [self[k] for k in self]


class Pairs(list):
    """The same for a list of (id, text)."""

    def __iter__(self):
        return iter([(k, tr(v)) for k, v in list.__iter__(self)])


def known(text):
    """Translates a finished English text from the collectors, which run apart from the app and keep their messages in
    English. lang/phrases.json holds their sentences: {number}, {count} (a number with its noun), {size}, {text} (one
    more text to translate); other names stay as they are. A sentence that is not known stays English."""
    lang = _lang.get()
    if isinstance(text, Later):
        return tr(text)
    if lang == "en" or not text:
        return text
    if not _patterns:
        with open(os.path.join(DIR, "phrases.json"), encoding="utf-8") as f:
            # The most specific first: "{count} you starred or answered stayed." before "{count} stayed."
            _patterns.update((p, _pattern(p)) for p in sorted(json.load(f), key=lambda p: -len(PLACE.sub("", p))))
    if text.strip() in _patterns or text.strip() in words(lang):
        return tr(text)
    parts = re.split(r"(?<=[.?]) (?=[A-Z0-9])", text)
    out = [_phrase(p) for p in parts]
    return " ".join(o or p for o, p in zip(out, parts)) if len(parts) > 1 and any(out) else _phrase(text) or text


COUNT = re.compile(r"([0-9][0-9,]*) ([a-z][a-z ]+)")


def _pattern(phrase):
    kinds = {"number": "[0-9][0-9,]*", "count": COUNT.pattern.replace("(", "(?:"), "size": r"[0-9.,]+ [KMGT]?i?B"}
    return re.compile("".join(f"(?P<{p[1:-1]}>{kinds.get(p[1:-1], '.+?')})" if p.startswith("{") else re.escape(p)
                              for p in re.split(r"(\{[a-z_0-9]+\})", phrase)), re.S)


def _phrase(text):
    m = COUNT.fullmatch(text)
    if m and m.group(2) in words(_lang.get()):
        return counted(text)
    for phrase, rx in _patterns.items():
        m = rx.fullmatch(text)
        if m:
            how = {"text": known, "count": counted, "number": digits, "size": digits}
            return tr(phrase, **{k: how.get(k, str)(v) for k, v in m.groupdict().items()})
    return ""


def counted(text):
    """ "1,204 messages" in the language in use."""
    n, _, noun = text.partition(" ")
    return f"{digits(n)} {tr(noun)}"


def digits(text):
    """An English number as the language in use writes it: 1,204.5 is 1.204,5 in Danish and German."""
    return text if _lang.get() == "en" else text.translate({44: ".", 46: ","})


def fnum(v, spec):
    return digits(format(v, spec))


def pct(v):
    """72%, or 72 % where that is the custom."""
    return f"{v:.0f}{'' if _lang.get() == 'en' else chr(160)}%"


def cap(text):
    return text[:1].upper() + text[1:]


def low(text):
    """Lower case for a word in the middle of a sentence. German nouns keep their capital."""
    return text if _lang.get() == "de" else text.lower()


def low1(text):
    return text if _lang.get() == "de" else text[:1].lower() + text[1:]


DAYS = {"en": "Monday Tuesday Wednesday Thursday Friday Saturday Sunday", "da": "mandag tirsdag onsdag torsdag fredag lørdag søndag",
        "de": "Montag Dienstag Mittwoch Donnerstag Freitag Samstag Sonntag"}
MONTHS = {"en": "January February March April May June July August September October November December",
          "da": "januar februar marts april maj juni juli august september oktober november december",
          "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember"}


def weekday(t, short=False):
    name = DAYS[_lang.get()].split()[t.weekday()]
    return name[:2 if _lang.get() == "de" else 3] if short else name


def month(t, short=False):
    name = MONTHS[_lang.get()].split()[t.month - 1]
    return name[:3] if short else name


def day_month(t, short=True):
    return f"{t.day}{'' if _lang.get() == 'en' else '.'} {month(t, short)}"
