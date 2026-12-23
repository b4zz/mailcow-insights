"""Talks to VictoriaLogs and VictoriaMetrics. They listen on loopback, where every program on the server can reach them, so
they ask for a password: secrets/store_key, made by install.sh."""
import base64
import urllib.request

VL = "http://127.0.0.1:9428"
VM = "http://127.0.0.1:8428"
KEY_FILE = "/opt/mailcow-insights/secrets/store_key"
USER = "insights"


def ask(url, data=None, headers=None, timeout=60):
    """The open answer to a request; a context manager, like urlopen()."""
    if not url.startswith((VL + "/", VM + "/")):
        raise ValueError("not one of the stores")       # the password must not go anywhere else
    with open(KEY_FILE) as f:
        login = base64.b64encode(f"{USER}:{f.read().strip()}".encode()).decode()
    # Only to the two stores, checked above.
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
    return urllib.request.urlopen(urllib.request.Request(url, data, {**(headers or {}), "Authorization": f"Basic {login}"}), timeout=timeout)  # nosec B310
