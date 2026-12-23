#!/usr/bin/env python3
"""Compares the translations with the texts in the code. Run it after changing a text: python3 app/lang/check.py

Lists per language what is missing, what is no longer used, and where a {name} differs from the English text. Exits with
1 when something is missing or differs; the app then shows those texts in English. "--keys server" or "--keys browser"
prints all texts, for a new language: add it to LANGS in i18n.py and create lang/<code>.json and static/lang-<code>.json."""
import ast
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
PLACE = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
# Texts that reach tr() through a variable: words from the collectors, and status words the browser shows.
HOST = ["message", "messages", "Promotions", "Social", "Updates", "Primary", "Transactions"]
STATUS = ["needs fixing", "attention", "fixed", "stopped", "blocked", "no action", "on", "off", "yes", "no", "listed", "clean", "problem", "warning",
          "matches", "does not match", "running", "healthy", "unhealthy", "banned", "unban requested", "pass", "fail", "softfail", "neutral", "none",
          "sent", "bounced", "deferred", "expired", "reject", "quarantine", "test sent", "failed", "test failed", "High", "Medium", "Low", "hourly", "daily", "weekly", "Deferred",
          "B", "M"]


def constants(node):
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def table(node):
    """The texts in a table: the values of a dict, the second half of pairs."""
    if isinstance(node, ast.Dict):
        return [x for v in node.values for x in table(v)]
    if isinstance(node, ast.List) and all(isinstance(e, ast.Tuple) for e in node.elts):
        return [x for e in node.elts for x in table(e.elts[1])]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [x for e in node.elts for x in table(e)]
    return constants(node)


def python_texts(path):
    out, name = [], os.path.basename(path)
    for n in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
        if isinstance(n, ast.keyword) and n.arg == "names" and isinstance(n.value, ast.Dict):
            out += [x for x in table(n.value) if len(x) > 1]                    # names of the lines in a chart
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in ("RULE_LABELS", "PILL", "THREATS", "ABOUT"):
            what = n.targets[0].id
            out += [x for x in (constants(ast.Tuple([k for k in n.value.keys])) if what == "THREATS" else
                                [e.elts[1].value for e in n.value.elts] if what == "RULE_LABELS" else [v.elts[0].value for v in n.value.values]) if x]
        if isinstance(n, ast.comprehension) and isinstance(n.iter, ast.Tuple) and "mail queue" in constants(n.iter):
            out += constants(n.iter)
        if not isinstance(n, ast.Call):
            continue
        fn = n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
        if fn in ("tr", "mark", "Later") and n.args:
            first = n.args[0]
            out += [first.value] if isinstance(first, ast.Constant) else constants(first.body) + constants(first.orelse) if isinstance(first, ast.IfExp) else []
        elif fn in ("plural", "many") and len(n.args) > 1 and isinstance(n.args[1], ast.Constant):
            one = n.args[1].value
            out += [one, n.args[2].value if len(n.args) > 2 else one + "s"]
        elif fn in ("Words", "Pairs") and n.args:
            out += table(n.args[0])
        elif fn == "one_series" and isinstance(n.args[2], ast.Constant):
            out.append(n.args[2].value)
        elif fn == "alert" and name == "alerts.py":
            # alert(kind, key, severity, title, summary, facts, advice, …): all but the facts' values
            out += [x for a in n.args[3:5] for x in ([a.value] if isinstance(a, ast.Constant) else [])]
            out += [f.elts[0].value for f in getattr(n.args[5], "elts", []) if isinstance(f, ast.Tuple) and isinstance(f.elts[0], ast.Constant)] if len(n.args) > 5 else []
            out += [x.value for x in getattr(n.args[6], "elts", [n.args[6]]) if isinstance(x, ast.Constant)] if len(n.args) > 6 else []
    return out


def arguments(src, i):
    """The arguments of the call whose bracket opens at i, as source texts."""
    depth, start, out, quote = 0, i + 1, [], ""
    while True:
        c = src[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if not depth:
                return [*out, src[start:i].strip()]
        elif c == "," and depth == 1:
            out.append(src[start:i].strip())
            start = i + 1
        i += 1


def script_texts(path):
    src, out = open(path, encoding="utf-8").read(), []
    for m in re.finditer(r"\b(tr|plural)\(", src):
        if src[:m.start()].endswith("function "):
            continue
        a = arguments(src, m.end() - 1)
        words = [json.loads(x) if re.fullmatch(r'"(?:[^"\\]|\\.)*"', x) else None for x in a]
        if m.group(1) == "tr" and words[0]:
            out.append(words[0])
        elif m.group(1) == "plural" and len(a) > 1 and words[1]:
            out += [words[1], words[2] if len(a) > 2 else words[1] + "s"]
    return out


def texts(side):
    if side == "browser":
        out = [x for f in sorted(glob.glob(f"{APP}/static/*.js")) for x in script_texts(f)] + STATUS
    else:
        out = [x for f in sorted(glob.glob(f"{APP}/*.py")) if not f.endswith("i18n.py") for x in python_texts(f)] + HOST
        out += json.load(open(f"{HERE}/phrases.json", encoding="utf-8"))
        kinds = f"{APP}/../collector/sender_types.py"
        if os.path.exists(kinds):
            for n in ast.walk(ast.parse(open(kinds, encoding="utf-8").read())):
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "TYPES":
                    out += table(n.value)
        for f in sorted(glob.glob(f"{APP}/static/*.html")):
            out += [x for x in re.findall(r"\{\{([^{}]+(?:\{site\}[^{}]*)?)\}\}", open(f, encoding="utf-8").read()) if x not in ("SITE", "LANG", "LANGS", "FILES")]
    return list(dict.fromkeys(x.strip() for x in out if re.search("[A-Za-z]", x)))


def main():
    if sys.argv[1:2] == ["--keys"]:
        print(json.dumps(texts(sys.argv[2]), ensure_ascii=False, indent=0))
        return 0
    bad = 0
    sys.path.insert(0, APP)
    from i18n import LANGS
    for lang in [x for x in LANGS if x != "en"]:
        for side, path in (("server", f"{HERE}/{lang}.json"), ("browser", f"{APP}/static/lang-{lang}.json")):
            want = texts(side)
            have = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
            missing = [x for x in want if not have.get(x)]
            wrong = [x for x in want if have.get(x) and sorted(set(PLACE.findall(x))) != sorted(set(PLACE.findall(have[x])))]
            stale = [x for x in have if x not in want]
            bad += len(missing) + len(wrong)
            print(f"{lang} {side}: {len(want)} texts, {len(missing)} missing, {len(wrong)} with other {{names}}, {len(stale)} no longer used")
            for title, rows in (("missing", missing), ("other names", wrong), ("not used", stale)):
                for x in rows[:400]:
                    print(f"  {title}: {x}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
