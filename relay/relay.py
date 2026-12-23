"""Two narrow doors, so that no other container needs the whole of Docker or rspamd.

  relay.py docker   a socket in /relay for Vector: list containers, look at one, read its logs, follow events. Nothing can
                    be changed or started, and the environment of a container, which holds passwords, is taken out.
  relay.py rspamd   http://127.0.0.1:11335/metrics for VictoriaMetrics. rspamd's own socket needs no password and can also
                    train the filter and change its settings, so nothing else of it is passed on.
"""
import http.client
import http.server
import json
import os
import re
import select
import socket
import socketserver
import sys

DOCKER, RSPAMD = "/var/run/docker.sock", "/rspamd/rspamd.sock"
LISTEN = "/relay/docker.sock"
VERSION = r"(?:/v\d{1,2}\.\d{1,3})?"
READ = re.compile(VERSION + r"/(?:_ping|version|events|containers/json|containers/[A-Za-z0-9][A-Za-z0-9_.-]*/logs)(?:\?[!-~]*)?")
LOOK = re.compile(VERSION + r"/containers/[A-Za-z0-9][A-Za-z0-9_.-]*/json(?:\?[!-~]*)?")


class Unix(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=30)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class Door(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def address_string(self):
        return "-"

    def log_request(self, *_):
        pass

    def answer(self, status, body, kind="application/json"):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def refuse(self):
        self.log_message("refused: %s %s", self.command, self.path[:200])
        self.answer(403, b'{"message":"not allowed here"}')

    def fetched(self, path):
        """One whole answer from the other side."""
        c = Unix(self.server.behind)
        try:
            c.request("GET", path, headers={"Connection": "close"})
            r = c.getresponse()
            return r.status, r.read(), r.getheader("Content-Type") or "application/json"
        finally:
            c.close()

    def do_GET(self):
        if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Length", "0") != "0":
            return self.refuse()
        try:
            self.pass_on()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except (OSError, ValueError, http.client.HTTPException) as e:
            self.log_message("%s", e)
            self.answer(502, b'{"message":"no answer"}')

    do_HEAD = do_GET
    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_CONNECT = do_TRACE = refuse


class Docker(Door):
    def pass_on(self):
        if LOOK.fullmatch(self.path) and self.command == "GET":
            status, body, kind = self.fetched(self.path)
            if status == 200:
                about = json.loads(body)
                about.get("Config", {})["Env"] = []
                body = json.dumps(about).encode()
            return self.answer(status, body, kind)
        if not READ.fullmatch(self.path):
            return self.refuse()
        # Logs and events go on for as long as the reader wants them, so these are passed on as they come. The request is
        # written anew: nothing else that was sent reaches Docker.
        self.close_connection = True
        self.connection.settimeout(None)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(self.server.behind)
            s.sendall(f"{self.command} {self.path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode("ascii"))
            while True:
                ready, _, _ = select.select([s, self.connection], [], [])
                if self.connection in ready:
                    return              # the reader left, or wants a second thing on this connection
                data = s.recv(65536)
                if not data:
                    return
                self.connection.sendall(data)


class Rspamd(Door):
    def pass_on(self):
        if self.path != "/metrics":
            return self.refuse()
        self.answer(*self.fetched("/metrics"))


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 128        # Vector asks about all containers at once; Python's own 5 turned some away


def main(which):
    if which == "docker":
        if os.path.exists(LISTEN):
            os.unlink(LISTEN)
        os.umask(0o177)
        server, server_behind = UnixServer(LISTEN, Docker), DOCKER
    elif which == "rspamd":
        server, server_behind = http.server.ThreadingHTTPServer(("127.0.0.1", 11335), Rspamd), RSPAMD
    else:
        sys.exit(__doc__)
    server.behind = server_behind
    print(f"relay for {which} ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
