"""The macOS rule for the tests that are not about it (harness/ports.py, require_mac).

Off macOS every arm refuses to start (ports.require_mac: no sandbox-exec, so no write boundary, no Keychain barrier and
no sandbox_rules). The tests that run an arm with stand-ins (a mocked subprocess, a stand-in client, a scratch folder)
are about something else, and ran on Linux CI before that rule. Here, off macOS only, require_mac passes for them:
`allow()` / `restore()` around a module (setUpModule, tearDownModule), `allow_in(case)` for one test class (setUp). On
the Mac nothing changes: the rule passes there anyway, and every sandbox-exec is the real one.

Nothing else changes: ports.sandboxed still puts sandbox-exec in front of the command, so a test that would really run
it is skipped off macOS (ON_MAC), as before. The tests of the refusal itself (test_port_guard.OnlyOnTheMac) use none of
this: they set the platform to linux and expect it.
"""
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "harness"))
import ports  # noqa: E402

ON_MAC = sys.platform == "darwin" and os.path.exists(ports.SANDBOX_EXEC)
_PATCH = mock.patch.object(ports, "require_mac", lambda who: None)
_started = []


def allow():
    """From here to restore(), off macOS: ports.require_mac passes."""
    if not ON_MAC and not _started:
        _PATCH.start()
        _started.append(True)


def restore():
    if _started:
        _PATCH.stop()
        _started.clear()


def allow_in(case):
    """For the test `case`, off macOS: ports.require_mac passes."""
    if not ON_MAC:
        p = mock.patch.object(ports, "require_mac", lambda who: None)
        p.start()
        case.addCleanup(p.stop)
