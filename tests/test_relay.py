"""python3 tests/test_relay.py: what the relay lets through to Docker and rspamd, and what it does not."""
import http.server
import json
import os
import shutil
import socket
import socketserver
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "relay"))
import relay  # noqa: E402

SEEN = []


class Behind(http.server.BaseHTTPRequestHandler):
    """Plays Docker, or rspamd."""
    protocol_version = "HTTP/1.1"

    def address_string(self):
        return "-"

    def log_message(self, *_):
        pass

    def do_GET(self):
        SEEN.append((self.command, self.path, dict(self.headers)))
        body = json.dumps({"Id": "abc", "Name": "/x", "Config": {"Env": ["DBPASS=secret"], "Tty": False}}).encode() if self.path.endswith("/json") else b"some text"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_DELETE = do_PUT = do_HEAD = do_GET


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class Relay(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir="/tmp")       # the name of a socket must be short
        self.addCleanup(shutil.rmtree, self.d)
        SEEN.clear()
        self.serve(Server(f"{self.d}/behind", Behind))
        for name, door in (("docker", relay.Docker), ("rspamd", relay.Rspamd)):
            s = relay.UnixServer(f"{self.d}/{name}", door)
            s.behind = f"{self.d}/behind"
            self.serve(s)

    def serve(self, s):
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)

    def test_many_at_once(self):
        """Vector asks about all containers in the same moment when it starts; nobody may be turned away."""
        s = relay.UnixServer(f"{self.d}/busy", relay.Docker)        # not taking anyone in yet
        self.addCleanup(s.server_close)
        for _ in range(60):
            c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(c.close)
            c.setblocking(False)
            c.connect(f"{self.d}/busy")

    def say(self, door, raw):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(f"{self.d}/{door}")
            s.sendall(raw)
            out = b""
            while data := s.recv(65536):
                out += data
            return out

    def get(self, door, path, method="GET", more=""):
        out = self.say(door, f"{method} {path} HTTP/1.1\r\nHost: x\r\n{more}\r\n".encode())
        return int(out.split()[1]), out.partition(b"\r\n\r\n")[2]

    def test_reading(self):
        for path in ("/_ping", "/version", "/v1.44/version", "/v1.44/containers/json?all=1&filters=%7B%7D", "/v1.44/events?since=1", "/v1.44/containers/abc/logs?follow=true&stdout=true"):
            with self.subTest(path):
                self.assertEqual(self.get("docker", path)[0], 200)
                self.assertEqual(SEEN[-1][1], path)

    def test_environment_is_taken_out(self):
        code, body = self.get("docker", "/v1.44/containers/abc/json")
        self.assertEqual((code, json.loads(body)["Config"]), (200, {"Env": [], "Tty": False}))

    def test_nothing_else(self):
        for method, path in (("POST", "/v1.44/containers/create"), ("POST", "/containers/abc/exec"), ("POST", "/containers/abc/logs"), ("DELETE", "/containers/abc"), ("PUT", "/containers/abc/archive?path=/"),
                             ("GET", "/containers/abc/archive?path=/"), ("GET", "/containers/abc/export"), ("GET", "/images/json"), ("GET", "/secrets"), ("GET", "/containers/abc/../../secrets"),
                             ("GET", "/containers/abc%2f..%2fx/logs/../archive"), ("GET", "http://x/containers/abc/archive"), ("GET", "/containers/abc/json/../archive"),
                             ("GET", "/containers/abc/top"), ("GET", "/containers/abc/attach/ws"), ("GET", "/info"), ("HEAD", "/containers/abc/json"), ("PATCH", "/version"), ("BREW", "/version")):
            with self.subTest(f"{method} {path}"):
                self.assertIn(self.get("docker", path, method)[0], (400, 403, 501))
        self.assertEqual(SEEN, [])

    def test_no_second_request_behind_the_first(self):
        evil = "POST /containers/create HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"
        try:
            self.say("docker", f"GET /version HTTP/1.1\r\nHost: x\r\n\r\n{evil}".encode())
        except ConnectionError:
            pass
        self.get("docker", "/version", more=f"Content-Length: {len(evil)}\r\n")
        self.get("docker", "/version", more="Transfer-Encoding: chunked\r\n")
        self.get("docker", "/version", more="Upgrade: tcp\r\nConnection: Upgrade\r\n")
        self.assertTrue(all((m, p) == ("GET", "/version") for m, p, _ in SEEN))
        self.assertFalse([h for _, _, h in SEEN if "Upgrade" in h])

    def test_rspamd(self):
        self.assertEqual(self.get("rspamd", "/metrics"), (200, b"some text"))
        SEEN.clear()
        for method, path in (("POST", "/learnspam"), ("GET", "/stat"), ("GET", "/metrics?x"), ("POST", "/metrics"), ("GET", "/statreset"), ("GET", "/metrics/../errors")):
            with self.subTest(path):
                self.assertEqual(self.get("rspamd", path, method)[0], 403)
        self.assertEqual(SEEN, [])

    def test_other_side_is_away(self):
        os.unlink(f"{self.d}/behind")
        for door, path in (("docker", "/version"), ("docker", "/containers/a/json"), ("rspamd", "/metrics")):
            self.assertEqual(self.get(door, path)[0], 502)


if __name__ == "__main__":
    unittest.main()
