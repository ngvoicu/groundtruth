#!/usr/bin/env python3
"""The ports groundtruth may use, in one place: never 8317 (the owner's live gateway) or 8787 (reserved), and a gateway
groundtruth measures through is a scratch one on 127.0.0.1, ports 18500 to 18599.

harness/parity.py, harness/limits.py and harness/codex_cache_ab.py keep their own copies of the two constants (they
predate this module); test/test_ports.py checks that every copy agrees and that every runner refuses 8317 and 8787.
The one exception is harness/discover.py, which reads the owner's Provimux's model lists (a management request, no
model request) on this Mac: docs/discovery.md. open_url is the one way the harness's Python sends HTTP.
"""
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

FORBIDDEN_PORTS = (8317, 8787)   # the owner's live gateway, and a reserved one: never
PORT_RANGE = (18500, 18599)      # the scratch gateways' ports
DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):(.*)$")
# bare host:port (with optional userinfo, IPv6 brackets, or hostname/IPv4) when a caller passes no scheme
_HOSTPORT_RE = re.compile(r"^(?:[^\s/@]+@)?(?:\[[^\]]+\]|[A-Za-z0-9._-]+):\d+$")
PORT_KEY = re.compile(r"port", re.I)


def _parse_authority(netloc, scheme, url, who):
    """Return (hostname, effective_port) for an authority string, defaulting special-scheme ports."""
    try:
        parsed = urllib.parse.urlsplit(f"//{netloc}")
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise SystemExit(f"{who}: {url!r} is refused: its port is not a number") from None
    if port is None:
        port = DEFAULT_PORTS.get(scheme)
    return host, port


def check_port(port, who="the gateway"):
    """A scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE. Returns it."""
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"{who}: port {port} is refused (the owner's live gateway, or reserved)")
    if not (isinstance(port, int) and PORT_RANGE[0] <= port <= PORT_RANGE[1]):
        raise SystemExit(f"{who}: port {port} is refused: a scratch gateway uses {PORT_RANGE[0]} to {PORT_RANGE[1]}")
    return port


def check_url(url, who="--base-url"):
    """A URL groundtruth sends to: never targeting destination port 8317 or 8787, whatever the host formatting
    (IPv6 brackets, percent-encoded authority, default scheme port, WHATWG special-scheme slash/backslash spelling,
    or a bare host:port without a scheme); a malformed authority or non-numeric port is refused too. Ports appearing
    only in a path, query string, or fragment are allowed. Returns it."""
    s = url.strip().replace("\t", "").replace("\r", "").replace("\n", "")
    prefix = re.split(r"[/?#]", s, maxsplit=1)[0]
    try:
        raw = urllib.parse.urlsplit(s)
    except ValueError:
        raise SystemExit(f"{who}: {url!r} is refused: invalid URL authority") from None
    scheme_match = _SCHEME_RE.match(s)
    scheme = (scheme_match.group(1) if scheme_match else raw.scheme).lower()
    authorities = []
    if scheme_match and scheme in DEFAULT_PORTS:
        # WHATWG special schemes treat backslashes as slashes and ignore slash count right after scheme:
        after_slashes = scheme_match.group(2).replace("\\", "/").lstrip("/")
        authorities.append(re.split(r"[/?#]", after_slashes, maxsplit=1)[0])
        if raw.netloc and raw.netloc not in authorities:
            authorities.append(raw.netloc)
    elif raw.netloc or s.startswith("//") or "://" in s[:len(prefix) + 3]:
        authorities.append(raw.netloc)
    elif prefix and not s.startswith("/"):
        if _HOSTPORT_RE.match(prefix):
            authorities.append(prefix)
        else:
            unq = urllib.parse.unquote(prefix)
            if _HOSTPORT_RE.match(unq):
                authorities.append(unq)
    for auth in authorities:
        variants = [auth]
        if scheme in DEFAULT_PORTS and "\\" in auth:
            variants.append(auth.split("\\", 1)[0])
        unq = urllib.parse.unquote(auth)
        if unq != auth:
            variants.append(unq)
            if scheme in DEFAULT_PORTS:
                norm_unq = re.split(r"[/?#]", unq.replace("\\", "/").lstrip("/"), maxsplit=1)[0]
                if norm_unq != unq:
                    variants.append(norm_unq)
        for candidate in variants:
            _, port = _parse_authority(candidate, scheme, url, who)
            if port in FORBIDDEN_PORTS:
                raise SystemExit(f"{who}: port {port} is refused (the owner's live gateway, or reserved)")
    return url


# --- the one way the harness's Python sends HTTP: open_url --------------------------------------------------------
#
# Every HTTP request the Python of harness/, scripts/ and results/ makes goes through open_url (test/test_port_guard.py
# fails on any other: urlopen, build_opener, http.client, requests, a socket's connect, curl). It
# - uses no proxy, whatever the environment or the system says;
# - follows no redirect: a 3xx is an HTTPError, its Location never asked (no endpoint the harness reads redirects:
#   providers.dev's data files, OpenRouter's, OpenAI's, Anthropic's and ChatGPT's usage endpoints answered 200 or 4xx
#   to a plain GET on 2026-12-03);
# - checks the destination where urllib actually connects: the host and port of the connection it builds, after its
#   own parsing and unquoting (an encoded authority cannot hide a port), refused when the port is 8317 or 8787.
# Processes the harness starts (Pi, the vendors' clients, a scratch Provimux) run under sandbox-exec, whose profile
# holds sandbox_rules(): macOS refuses them any connection to either port, whatever follows a redirect there; and the
# harness runs only on macOS (require_mac). The TypeScript probe sends with fetchGuarded (src/ports.ts).

def sandbox_rules():
    """The Seatbelt rules every sandbox profile of the harness holds: no outgoing connection to a forbidden port,
    whatever the host (127.0.0.1, ::1, a name, another machine). Read at each call (the tests put stand-in ports in
    FORBIDDEN_PORTS to see a connection refused without ever making one to 8317 or 8787)."""
    return "(deny network-outbound %s)" % " ".join(f'(remote ip "*:{int(p)}")' for p in FORBIDDEN_PORTS)


SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def require_mac(who):
    """The harness runs only on the owner's Mac: every process it starts is confined by sandbox-exec (the write
    boundary, the Keychain barrier, sandbox_rules). Anywhere else an arm refuses to start (SystemExit, one line)."""
    if sys.platform != "darwin" or not os.path.exists(SANDBOX_EXEC):
        raise SystemExit(f"{who}: refused: the harness runs only on macOS, under {SANDBOX_EXEC} (this is "
                         f"{sys.platform})")


def sandboxed(argv, profile, who):
    """`argv` under sandbox-exec with `profile`; refused anywhere but macOS (require_mac)."""
    require_mac(who)
    return ["sandbox-exec", "-p", profile, *argv]


def check_destination(host, port, who="open_url"):
    """The host and port a connection is about to be made to: refused when the port is 8317 or 8787 (any host)."""
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"{who}: {host}:{port} is refused (the owner's live gateway, or reserved)")
    return host, port


class _Checked:
    """An http.client connection that checks its own host and port (as http.client parsed them, and again as the
    tunnel would use them) when it is built and before it connects."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        check_destination(self.host, self.port)

    def connect(self):
        check_destination(self.host, self.port)
        if self._tunnel_host:
            check_destination(self._tunnel_host, self._tunnel_port)
        return super().connect()


class _CheckedHTTP(_Checked, http.client.HTTPConnection):
    pass


class _CheckedHTTPS(_Checked, http.client.HTTPSConnection):
    pass


class _HTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_CheckedHTTP, req)


class _HTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_CheckedHTTPS, req, context=self._context)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: its Location is never asked."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"{msg}: a redirect, refused (not followed)", headers, fp)


def open_url(req, data=None, timeout=60, context=None):
    """urllib.request.urlopen as the harness sends: http or https only, no proxy, no redirect, and the destination
    checked where the connection is made (check_destination). `req`: a URL or a urllib.request.Request. Returns
    urlopen's answer; raises HTTPError (a 3xx among them) and URLError as urlopen does, SystemExit for a refused
    destination (nothing sent)."""
    if isinstance(req, str):
        req = urllib.request.Request(req)
    if req.type not in ("http", "https"):
        raise SystemExit(f"open_url: {req.type!r} is refused: http or https only")
    check_url(req.full_url, "open_url")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _HTTP(), _HTTPS(context=context),
                                         _NoRedirect())
    return opener.open(req, data, timeout)


def check_saved(value, who):
    """Any saved setting a run reads (a Pi agent folder's models.json or settings.json, a saved base URL): every
    text in it is checked as check_url does, and every value under a key naming a port (port, gatewayPort,
    gateway-port) is refused when it is 8317 or 8787, as a number or a text. Returns the value."""
    def walk(v, path):
        if isinstance(v, dict):
            for k, x in v.items():
                where = f"{path}.{k}"
                if PORT_KEY.search(str(k)) and str(x).strip() in map(str, FORBIDDEN_PORTS):
                    raise SystemExit(f"{who}: {where} {x} is refused (the owner's live gateway, or reserved)")
                walk(x, where)
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]")
        elif isinstance(v, str):
            check_url(v, f"{who}: {path}")
    walk(value, "")
    return value


def check_saved_folder(folder, who):
    """check_saved on every JSON file directly in a folder (a Pi agent folder: models.json, settings.json, ...) but a
    credential file (auth*.json, never read here). A file that is not JSON is refused: what it would point Pi at
    cannot be checked."""
    if not os.path.isdir(folder):
        return
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not (name.endswith(".json") and os.path.isfile(path)) or name.startswith("auth"):
            continue
        try:
            with open(path) as f:
                data = json.load(f)
        except ValueError:
            raise SystemExit(f"{who}: {path} is not JSON, so the address it saves cannot be checked") from None
        check_saved(data, f"{who}: {name}")
