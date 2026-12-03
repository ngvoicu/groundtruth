#!/usr/bin/env python3
"""The ports groundtruth may use, in one place: never 8317 (the owner's live gateway) or 8787 (reserved), and a gateway
groundtruth measures through is a scratch one on 127.0.0.1, ports 18500 to 18599.

harness/parity.py, harness/limits.py and harness/codex_cache_ab.py keep their own copies of the two constants (they
predate this module); test/test_ports.py checks that every copy agrees and that every runner refuses 8317 and 8787.
The one exception is harness/discover.py, which reads the owner's Provimux's model lists (a management request, no
model request) on this Mac: docs/discovery.md. Nothing here sends anything.
"""
import json
import os
import re
import urllib.parse

FORBIDDEN_PORTS = (8317, 8787)   # the owner's live gateway, and a reserved one: never
PORT_RANGE = (18500, 18599)      # the scratch gateways' ports
# either port after a colon anywhere in a text (a host and port with no scheme, a URL in any spelling of the host)
FORBIDDEN_IN_TEXT = re.compile(r":\s*(?:%s)(?!\d)" % "|".join(map(str, FORBIDDEN_PORTS)))
PORT_KEY = re.compile(r"port", re.I)


def check_port(port, who="the gateway"):
    """A scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE. Returns it."""
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"{who}: port {port} is refused (the owner's live gateway, or reserved)")
    if not (isinstance(port, int) and PORT_RANGE[0] <= port <= PORT_RANGE[1]):
        raise SystemExit(f"{who}: port {port} is refused: a scratch gateway uses {PORT_RANGE[0]} to {PORT_RANGE[1]}")
    return port


def check_url(url, who="--base-url"):
    """A URL groundtruth sends to: never on port 8317 or 8787, whatever the host, and whether or not it has a scheme
    (a host and port alone); a port that is no number is refused too. Returns it."""
    try:
        port = urllib.parse.urlsplit(url).port
    except ValueError:
        raise SystemExit(f"{who}: {url!r} is refused: its port is not a number") from None
    if port in FORBIDDEN_PORTS or FORBIDDEN_IN_TEXT.search(url):
        raise SystemExit(f"{who}: port {port or 'in ' + repr(url)} is refused (the owner's live gateway, or reserved)")
    return url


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
