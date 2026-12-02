#!/usr/bin/env python3
"""The ports groundtruth may use, in one place: never 8317 (the owner's live gateway) or 8787 (reserved), and a gateway
groundtruth measures through is a scratch one on 127.0.0.1, ports 18500 to 18599.

harness/parity.py, harness/limits.py and harness/codex_cache_ab.py keep their own copies of the two constants (they
predate this module); test/test_ports.py checks that every copy agrees and that every runner refuses 8317 and 8787.
The one exception is harness/discover.py, which reads the owner's Provimux's model lists (a management request, no
model request) on this Mac: docs/discovery.md. Nothing here sends anything.
"""
import urllib.parse

FORBIDDEN_PORTS = (8317, 8787)   # the owner's live gateway, and a reserved one: never
PORT_RANGE = (18500, 18599)      # the scratch gateways' ports


def check_port(port, who="the gateway"):
    """A scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE. Returns it."""
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"{who}: port {port} is refused (the owner's live gateway, or reserved)")
    if not (isinstance(port, int) and PORT_RANGE[0] <= port <= PORT_RANGE[1]):
        raise SystemExit(f"{who}: port {port} is refused: a scratch gateway uses {PORT_RANGE[0]} to {PORT_RANGE[1]}")
    return port


def check_url(url, who="--base-url"):
    """A URL groundtruth sends to: never on port 8317 or 8787, whatever the host. Returns it."""
    port = urllib.parse.urlsplit(url).port
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"{who}: port {port} is refused (the owner's live gateway, or reserved)")
    return url
