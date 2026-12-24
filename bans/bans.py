#!/usr/bin/env python3
"""Copies mailcow's fail2ban state out of redis into a JSON file for Insights.

Runs as its own container so the web-facing Insights app never holds the redis
password (which would also unlock mailcow's sessions). Only reads, and only these keys:

  F2B_ACTIVE_BANS  network -> expiry (unix time)
  F2B_PERM_BANS    network -> since (denylist)
  F2B_QUEUE_UNBAN  networks an admin asked to unban
  F2B_OPTIONS      ban time, attempts, window (JSON)
"""
import json
import os
import socket
import sys
import time

HOST = os.environ.get("REDIS_HOST", "127.0.0.1")
PORT = int(os.environ.get("REDIS_PORT", "7654"))
PASSWORD = open(os.environ.get("REDIS_PASS_FILE", "/run/secrets/redis_pass")).read().strip()
OUT = os.environ.get("BANS_FILE", "/state/bans.json")
INTERVAL = int(os.environ.get("BANS_INTERVAL", "15"))


class Redis:
    def __init__(self):
        self.sock = socket.create_connection((HOST, PORT), timeout=10)
        self.f = self.sock.makefile("rb")
        if PASSWORD:
            self.cmd("AUTH", PASSWORD)

    def cmd(self, *args):
        out = b"*%d\r\n" % len(args)
        for a in args:
            a = a.encode() if isinstance(a, str) else a
            out += b"$%d\r\n%s\r\n" % (len(a), a)
        self.sock.sendall(out)
        return self.read()

    def read(self):
        line = self.f.readline()
        if not line:
            raise ConnectionError("redis closed the connection")
        kind, rest = line[:1], line[1:-2]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RuntimeError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            n = int(rest)
            if n < 0:
                return None
            data = self.f.read(n + 2)[:-2]
            return data.decode("utf-8", "replace")
        if kind == b"*":
            n = int(rest)
            return None if n < 0 else [self.read() for _ in range(n)]
        raise RuntimeError(f"unexpected reply {line!r}")

    def hgetall(self, key):
        flat = self.cmd("HGETALL", key) or []
        return dict(zip(flat[::2], flat[1::2]))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def snapshot(r):
    def ints(d):
        out = {}
        for k, v in d.items():
            try:
                out[k] = int(float(v))
            except (TypeError, ValueError):
                out[k] = None
        return out

    try:
        options = json.loads(r.cmd("GET", "F2B_OPTIONS") or "{}")
    except ValueError:
        options = {}
    keep = ("ban_time", "ban_time_increment", "max_ban_time", "max_attempts", "retry_window", "netban_ipv4", "netban_ipv6")
    return {
        "at": int(time.time()),
        "active": ints(r.hgetall("F2B_ACTIVE_BANS")),
        "denylist": ints(r.hgetall("F2B_PERM_BANS")),
        "queued_unban": sorted(r.hgetall("F2B_QUEUE_UNBAN")),
        "options": {k: options[k] for k in keep if k in options},
    }


def write(data):
    tmp = OUT + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, OUT)


def main():
    os.umask(0o027)     # for the app, which shares this container's group, and nobody else
    r = None
    while True:
        try:
            if r is None:
                r = Redis()
            write(snapshot(r))
        except Exception as e:  # redis restarts with mailcow; just reconnect next round
            print(f"bans: {e}", file=sys.stderr, flush=True)
            if r:
                r.close()
            r = None
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
