#!/usr/bin/python3 -I
"""Adds Insights' two mounts to mailcow's docker-compose.override.yml, or takes them out again.

  override.py add FILE BASE | remove FILE

Other add-ons may have entries for the same containers, also between ours, so only our own lines are ever touched: those
that mount to the places in OURS. Exits 0 when nothing changed, 3 when the file was changed, 1 when it cannot be done safely."""
import os
import re
import sys

MARK = "# insights"
OURS = re.compile(r"\s*- \S+:(/insights/auth\.php:ro|/run/insights)\s*(# insights)?\s*")


def mounts(base):
    return {"php-fpm-mailcow": [f"{base}/mailcow/auth.php:/insights/auth.php:ro"], "nginx-mailcow": [f"{base}/run:/run/insights"]}


def bare(line):
    return re.sub(r"\s*# insights\s*$", "", line).strip()


def end_of(lines, start, indent):
    """First line after `start` that is not deeper than indent. Comments and blank lines do not end a block."""
    i = start + 1
    while i < len(lines):
        s = lines[i].strip()
        if s and not s.startswith("#") and len(lines[i]) - len(lines[i].lstrip()) <= indent:
            break
        i += 1
    while i > start + 1 and (not lines[i - 1].strip() or lines[i - 1].lstrip().startswith("#")):
        i -= 1
    return i


def find(lines, name, start, end, indent):
    for i in range(start, end):
        if re.match(rf"^ {{{indent}}}[\"']?{re.escape(name)}[\"']?\s*:", lines[i]):
            return i
    return None


def add(lines, base):
    if any("\t" in line[:len(line) - len(line.lstrip())] for line in lines):
        raise SystemExit("the override file is indented with tabs")
    if (at := find(lines, "services", 0, len(lines), 0)) is None:
        lines = lines + [f"services: {MARK}"]
        at = len(lines) - 1
    elif re.sub(r"#.*", "", lines[at].split(":", 1)[1]).strip():
        raise SystemExit("the override file writes services on one line")
    for service, volumes in mounts(base).items():
        end = end_of(lines, at, 0)
        first = next((i for i in range(at + 1, end) if lines[i].strip() and not lines[i].lstrip().startswith("#")), None)
        step = len(lines[first]) - len(lines[first].lstrip()) if first is not None else 2
        pad = " " * step
        s = find(lines, service, at + 1, end, step)
        if s is None:
            lines[end:end] = [f"{pad}{service}: {MARK}", f"{pad}  volumes: {MARK}", *(f"{pad}    - {v} {MARK}" for v in volumes)]
            continue
        if re.sub(r"#.*", "", lines[s].split(":", 1)[1]).strip():
            raise SystemExit(f"the override file writes {service} on one line")
        s_end = end_of(lines, s, step)
        inner = next((len(l) - len(l.lstrip()) for l in lines[s + 1:s_end] if l.strip() and not l.lstrip().startswith("#")), step + 2)
        v = find(lines, "volumes", s + 1, s_end, inner)
        if v is None:
            lines[s_end:s_end] = [f"{' ' * inner}volumes: {MARK}", *(f"{' ' * inner}  - {x} {MARK}" for x in volumes)]
            continue
        if re.sub(r"#.*", "", lines[v].split(":", 1)[1]).strip():
            raise SystemExit(f"the override file writes the volumes of {service} on one line")
        item = next((l for l in lines[v + 1:s_end] if l.lstrip().startswith("- ")), None)
        dash = " " * (len(item) - len(item.lstrip())) if item else " " * (inner + 2)
        lines[v + 1:v + 1] = [f"{dash}- {x} {MARK}" for x in volumes]
    return lines


def in_place(lines, base):
    """True when our mounts are there, each under its own container, and nothing else of ours is."""
    seen, service = [], None
    for line in lines:
        if m := re.match(r"\s*[\"']?([\w-]+-mailcow)[\"']?\s*:\s*(#.*)?$", line):
            service = m[1]
        elif OURS.fullmatch(line):
            seen.append((service, bare(line)))
    return sorted(seen) == sorted((s, f"- {v}") for s, volumes in mounts(base).items() for v in volumes)


def remove(lines):
    """Without our lines, and without headings that have nothing left under them because of that."""
    lines = [line for line in lines if not OURS.fullmatch(line)]
    for name in ("volumes", *mounts("")):
        i = 0
        while i < len(lines):
            m = re.match(rf"(\s+)[\"']?{re.escape(name)}[\"']?\s*:\s*(#.*)?$", lines[i])
            after = next((l for l in lines[i + 1:] if l.strip() and not l.lstrip().startswith("#")), "") if m else ""
            deep = len(after) - len(after.lstrip())
            if m and (deep < len(m[1]) or deep == len(m[1]) and not after.lstrip().startswith("- ")):
                del lines[i]
            else:
                i += 1
    at = find(lines, "services", 0, len(lines), 0)
    if at is not None and re.fullmatch(r"services:\s*(#.*)?", lines[at]) and end_of(lines, at, 0) == at + 1:     # Docker refuses it empty
        del lines[at]
    return lines


def main():
    what, path = sys.argv[1:3]
    old = open(path).read() if os.path.exists(path) else ""
    lines = old.splitlines()
    if what == "add":
        if in_place(lines, sys.argv[3]):
            return 0
        lines = add([line for line in lines if not OURS.fullmatch(line)], sys.argv[3])
    else:
        lines = remove(lines)
        if not any(re.match(r"\s*(php-fpm|nginx)-mailcow\s*:", line) for line in lines):
            lines = [line for line in lines if not re.search(r"# (BEGIN|END) insights\b", line)]
        if not [line for line in lines if line.strip() and not re.match(r"\s*#|services\s*:\s*(#.*)?$", line)]:
            lines = []
    new = "\n".join(lines) + "\n" if lines else ""
    if not new and what == "remove" and old:     # nothing left: Docker does not accept an empty file
        os.remove(path)
        return 3
    if new.splitlines() == old.splitlines():
        return 0
    tmp = path + ".insights-tmp"
    with open(tmp, "w") as f:
        f.write(new)
    if os.path.exists(path):
        os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
    return 3


if __name__ == "__main__":
    sys.exit(main())
