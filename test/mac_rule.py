"""The macOS rule for the tests that are not about it (harness/ports.py, require_mac and sandboxed).

Off macOS every arm refuses to start (ports.require_mac: no sandbox-exec, so no write boundary, no Keychain barrier and
no sandbox_rules), and ports.sandboxed refuses with it. The tests that run an arm with stand-ins (a mocked subprocess, a
stand-in client or gateway, a scratch folder) are about something else, and ran on Linux CI before that rule. Here,
off macOS only, for them: require_mac passes, and sandboxed leaves the command unwrapped, as the harness did off macOS
before the rule, so their stand-ins run as they did. `allow()` / `restore()` around a module (setUpModule,
tearDownModule), `allow_in(case)` for one test class (setUp). On the Mac nothing changes: the rule passes there anyway,
and every sandbox-exec is the real one.

The harness itself still refuses off macOS: the tests of the refusal (test_port_guard.OnlyOnTheMac) use none of this,
set the platform to linux and expect it.
"""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "harness"))
import ports  # noqa: E402

ON_MAC = sys.platform == "darwin" and os.path.exists(ports.SANDBOX_EXEC)


def _patches():
    return [mock.patch.object(ports, "require_mac", lambda who: None),
            mock.patch.object(ports, "sandboxed", lambda argv, profile, who: list(argv))]


_started = []


def allow():
    """From here to restore(), off macOS: ports.require_mac passes, ports.sandboxed leaves the command as it is."""
    if not ON_MAC and not _started:
        for p in _patches():
            p.start()
            _started.append(p)


def restore():
    while _started:
        _started.pop().stop()


def allow_in(case):
    """For the test `case`, off macOS: as allow()."""
    if not ON_MAC:
        for p in _patches():
            p.start()
            case.addCleanup(p.stop)
