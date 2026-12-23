"""Plays rspamd: answers everything on a socket that only rspamd's user may open, as in mailcow."""
import http.server
import os
import socketserver


class H(http.server.BaseHTTPRequestHandler):
    def address_string(self): return "-"
    def do_GET(self):
        b = b"rspamd_scanned_total 42\n"; self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    do_POST = do_GET

SOCKET = "/s/rspamd.sock"
os.chown("/s", 11333, 11333)
os.chmod("/s", 0o750)  # nosec B103
if os.path.exists(SOCKET):
    os.unlink(SOCKET)
server = socketserver.ThreadingUnixStreamServer(SOCKET, H)
os.chmod(SOCKET, 0o660)  # nosec B103
os.chown(SOCKET, 11333, 11333)
server.serve_forever()
