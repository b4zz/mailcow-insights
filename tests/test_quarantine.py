"""python3 tests/test_quarantine.py: release and delete reach mailcow whatever its port, address and certificate."""
import http.server
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "collector"))
import quarantine_actions as qa  # noqa: E402

asked = []


class Mailcow(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        asked.append((self.path, self.headers["Host"], self.rfile.read(int(self.headers["Content-Length"])).decode()))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_):
        pass


class Quarantine(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        qa.MAILCOW_CONF = f"{self.dir}/mailcow.conf"
        qa.mysql = lambda _: []

    def conf(self, text):
        with open(qa.MAILCOW_CONF, "w") as f:
            f.write(text)

    def test_address(self):
        for text, want in (("", ("127.0.0.1", 443)), ("HTTPS_PORT=8443\nHTTPS_BIND=\n", ("127.0.0.1", 8443)),
                           ("HTTPS_BIND=127.0.0.2\nHTTPS_PORT=443\n", ("127.0.0.2", 443)), ("HTTPS_BIND=0.0.0.0\n", ("127.0.0.1", 443)),
                           ("HTTPS_BIND=[2001:db8::5]\nHTTPS_PORT=444\n", ("2001:db8::5", 444))):
            self.conf(text)
            self.assertEqual(qa.web_address(), want)

    def test_other_port_and_own_certificate(self):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=other.example", "-keyout", f"{self.dir}/k",
                        "-out", f"{self.dir}/c"], check=True, capture_output=True)
        server = http.server.HTTPServer(("127.0.0.1", 0), Mailcow)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(f"{self.dir}/c", f"{self.dir}/k")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.conf(f"HTTPS_PORT={server.server_address[1]}\n")
        self.assertTrue(qa.qhandler("release", "ab" * 32, "mail.one.example"))
        self.assertEqual(asked, [("/qhandler/release/" + "ab" * 32, "mail.one.example", "quick_release=" + "ab" * 32)])


if __name__ == "__main__":
    unittest.main()
