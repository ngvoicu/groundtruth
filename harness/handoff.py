#!/usr/bin/env python3
"""The credential hand-off of a cache-parity window (docs/cache-parity.md, 3.1): one login for every arm.

The own client's login stays where its login put it, in the client's state folder under <client-home> (Codex CLI:
codex-cli/auth.json; the Devin CLI: devin-cli/data/devin/credentials.toml). Claude Code's is the owner's
`claude setup-token` token, saved by him alone in claude-code/oauth-token (mode 600; the owner's decision of
2026-11-29: Claude Code's own login would be written to the Keychain first): the own client gets it as
CLAUDE_CODE_OAUTH_TOKEN (harness/clients.py), the other arms as their Claude subscription credential, with no refresh
token. Just before a window the client's own status command runs there (`refresh`), then the **access token only**
goes to the arms that are not the own client:

- Pi straight to the provider (`write_pi_auth`): the token in Pi's own auth.json, mode 600, in the arm's agent folder.
  Codex: Pi's openai-codex provider, as a login; Claude: Pi's anthropic provider, which knows a login token
  (sk-ant-oat) from a key and adds Claude Code's identity itself. Devin: no Pi provider (no `pi` arm).
- The scratch gateway (`gateway_credential`): one Provimux credential file in its auth folder, mode 600, built from an
  allow-list of fields with the refresh token empty. Devin's login has no refresh token at all: its session token is
  the credential, as Provimux's own `-devin-login` stores it.

The Muse subscription (`meta-subscription`) has no login of Muse Code's in its state folder: on macOS Muse Code
stores its own login in the Keychain first (1.4.25: `credential_backend` keychain, a file only as a fallback), the
barrier Claude Code met. The measuring setup's login is the owner's one step instead (plan/muse-login.md): the
released Provimux's `-meta-login`, the device-code login Muse Code's own launcher makes with Muse Code's client id,
which mints the Muse Code key the subscription applies to and writes it to one file, `muse-code/meta-login/meta-*.json`
(mode 600). Muse Code gets that key as META_API_KEY (the lane its docs put first), the scratch gateway one Meta
credential built from it with no device token (so it cannot mint another key), and there is no `pi` arm (Pi has no
Meta provider of its own here).

So only the own client can ever refresh (rotate) the login. The token is never printed or logged, and written only to
those two files: Pi's goes when its driver closes, the gateway's with the gateway (`parity.py gateway-down --scratch
<window>` removes both after a crash). A token that expires before the window would end is
refused before anything is sent (`check_fresh`): the own client refreshes it on its next use, not the hand-off.
"""
import base64
import datetime as dt
import hashlib
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))

# Where each own client keeps its login, under <client-home> (harness/clients.py's state folders).
LOGIN_FILES = {
    "codex-subscription": ("codex", os.path.join("codex-cli", "auth.json")),
    "claude-subscription": ("claude", os.path.join("claude-code", "oauth-token")),
    "devin": ("devin", os.path.join("devin-cli", "data", "devin", "credentials.toml")),
    # a folder: Provimux names its login file by the account (meta-<email>-<hash>.json); exactly one must be there
    "meta-subscription": ("muse", os.path.join("muse-code", "meta-login")),
}
# Pi's own provider for each route it can reach straight.
PI_PROVIDER = {"openai-api": "openai", "anthropic-api": "anthropic", "openrouter": "openrouter",
               "codex-subscription": "openai-codex", "claude-subscription": "anthropic"}
META_BASE_URL = "https://api.meta.ai/v1"
MARGIN_S = 900          # a token must outlive the window's planned end by this much
REFRESH_FIELDS = ("refresh_token", "refreshToken", "refresh")


class Login:
    """A login's access part, read from the own client's file. `access` is the secret: never shown (repr hides it)."""

    def __init__(self, route, client, access, expires=None, account=None, plan=None, extra=None):
        self.route, self.client = route, client
        self.access = access
        self.expires = expires          # epoch seconds, or None (Devin's session token does not expire)
        self.account = account          # an id to hash for the account label, never shown
        self.plan = plan
        self.extra = dict(extra or {})

    def __repr__(self):
        return f"Login({self.route}, expires={self.expires}, access=<hidden>)"

    def label(self):
        """The account's public label: a hash of its id (or of the token where no id is known)."""
        return f"{self.client}:" + hashlib.sha256((self.account or self.access).encode()).hexdigest()[:12]


def _private(path, what):
    st = os.stat(path)
    if st.st_mode & 0o077:
        raise SystemExit(f"hand-off: {what} is readable by others (mode {st.st_mode & 0o777:o}): refused")
    if os.path.islink(path):
        raise SystemExit(f"hand-off: {what} is a link: refused")


def jwt_claims(tok):
    try:
        p = tok.split(".")[1]
        p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p))
    except (IndexError, ValueError):
        return {}


def _toml_values(text):
    """The `key = "value"` lines of a flat TOML file (Devin's credentials.toml), as a dict. Tables are not read."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "[")) or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if v[:1] in "\"'" and v[-1:] == v[:1]:
            v = v[1:-1]
        out[k.strip()] = v
    return out


def read_login(route, g):
    """The route's login from the own client's state folder under <client-home> `g` (mode 600, never a link)."""
    if route not in LOGIN_FILES:
        raise SystemExit(f"hand-off: {route} is not a login route")
    client, rel = LOGIN_FILES[route]
    path = os.path.join(g, rel)
    if client == "muse":
        return _read_muse(route, g, rel)
    if not os.path.isfile(path):
        first = ("save your `claude setup-token` token there (mode 600), then check it with "
                 if client == "claude" else "log the own client in first ")
        raise SystemExit(f"hand-off: no login file <client-home>/{rel}: {first}"
                         f"(python3 harness/night.py --date <today> login {client})")
    _private(path, f"<client-home>/{rel}")
    with open(path) as f:
        text = f.read()
    if client == "codex":
        t = json.loads(text)["tokens"]
        tok = t["access_token"]
        claims = jwt_claims(tok)
        auth = claims.get("https://api.openai.com/auth") or {}
        return Login(route, client, tok, expires=claims.get("exp"),
                     account=t.get("account_id") or auth.get("chatgpt_account_id"), plan=auth.get("chatgpt_plan_type"))
    if client == "claude":
        # the setup-token token, alone (clients.read_token checks the file and the token's shape; its expiry is not
        # in it: Anthropic gives a year). The hand-off has no refresh token to give: there is none.
        import clients as C
        tok = C.read_token(os.path.dirname(path))
        if not tok:
            raise SystemExit("hand-off: Claude Code's token file holds no token")
        return Login(route, client, tok, expires=None, account=None, plan=None)
    v = _toml_values(text)
    tok = v.get("windsurf_api_key") or v.get("api_key") or v.get("session_token")
    if not tok:
        raise SystemExit("hand-off: the Devin CLI's login file holds no session token")
    return Login(route, client, tok, expires=None, account=None, extra={"base_url": None})


def muse_login_file(g, rel=LOGIN_FILES["meta-subscription"][1]):
    """The one Provimux Meta login file of the measuring setup (<client-home>/muse-code/meta-login/meta-*.json), checked
    (the folder private and no link, the file mode 600 and no link), never opened here. SystemExit otherwise."""
    folder = os.path.join(g, rel)
    if not os.path.isdir(folder) or os.path.islink(folder):
        raise SystemExit(f"hand-off: no folder <client-home>/{rel}: the owner's Muse login step first (plan/muse-login.md)")
    _private(folder, f"<client-home>/{rel}")
    found = sorted(n for n in os.listdir(folder) if n.startswith("meta-") and n.endswith(".json"))
    if len(found) != 1:
        raise SystemExit(f"hand-off: <client-home>/{rel} holds {len(found)} Meta login files, not one: "
                         "the owner's Muse login step (plan/muse-login.md)")
    path = os.path.join(folder, found[0])
    if not os.path.isfile(path):
        raise SystemExit(f"hand-off: <client-home>/{rel}/{found[0]} is not a file")
    _private(path, f"<client-home>/{rel}/<the login file>")
    return path


def _read_muse(route, g, rel):
    """The measuring setup's Muse Code key from its Provimux Meta login file: the minted key (`api_key`), only when
    Meta said the subscription is active on it (`is_subs_active`), so that no window runs on pay-as-you-go."""
    with open(muse_login_file(g, rel)) as f:
        try:
            d = json.load(f)
        except ValueError:
            raise SystemExit("hand-off: the Meta login file is not JSON: the owner's Muse login step again") from None
    key = str(d.get("api_key") or "").strip()
    if not key or key.startswith("dca:"):
        raise SystemExit("hand-off: the Meta login file holds no minted Muse Code key: the owner's Muse login step again")
    if d.get("is_subs_active") is not True:
        raise SystemExit("hand-off: Meta did not mark the subscription active on the minted key (is_subs_active): "
                         "refused, a run could be billed as pay-as-you-go")
    return Login(route, "muse", key, expires=None, account=d.get("email") or None,
                 extra={"base_url": d.get("base_url") or META_BASE_URL})


def check_fresh(login, until, now=None):
    """Refuse a token that would expire before the window's planned end (plus MARGIN_S)."""
    if login.expires is None:
        return
    now = time.time() if now is None else now
    if login.expires <= now:
        raise SystemExit(f"hand-off: the {login.client} login's access token has expired: run the own client once "
                         "(its status or a request refreshes it), then start the window again")
    if login.expires < until + MARGIN_S:
        left = int((login.expires - now) / 60)
        raise SystemExit(f"hand-off: the {login.client} login's access token expires in {left} minutes, before the "
                         "window would end: run the own client once to refresh it, then start the window again")


def refresh(route, g, root, status_run=None):
    """The own client's status command in its state folder and sandbox (harness/clients.py), as every night does: it
    shows the subscription login (an API key is refused), and where the client refreshes on use, it refreshes."""
    import clients as C
    client = C.CLIENTS[LOGIN_FILES[route][0]]("m")
    if client.harness == "muse":
        # Muse Code has no status that shows a key it is given (its own login is not used): its state folder is
        # checked as every client's is, and the login file as the hand-off reads it
        C.state_folder(client, g, root, check_login=False)
        read_login(route, g)
        return
    C.state_folder(client, g, root, run=status_run)


def pi_env(login):
    """Pi direct's credential: the access token, as the run's GT_KEY."""
    if login.client == "devin":
        raise SystemExit("hand-off: Pi has no Devin provider (no `pi` arm on the devin route)")
    if login.client == "muse":
        raise SystemExit("hand-off: no `pi` arm on the Muse subscription (Pi reaches Meta through the scratch gateway)")
    return {"GT_KEY": login.access}


def write_private(path, data):
    """`data` (bytes) as the whole of `path`, mode 600, never through a link."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)


def pi_credential(route, credential, login):
    """The run's credential as Pi stores one. On the Codex plan, a ChatGPT login, the only kind Pi's provider for it
    takes: the access token with no refresh token, so that only the Codex CLI can ever refresh the login. On every
    other route a key, the Claude plan's token included."""
    if route == "codex-subscription":
        if login is None or not login.expires or not login.account:
            raise SystemExit("Pi's Codex login: the plan's login names no account or no expiry: refused, nothing sent")
        return {"type": "oauth", "access": login.access, "refresh": "", "expires": int(login.expires * 1000),
                "accountId": login.account}
    key = (credential or {}).get("GT_KEY")
    if not key:
        raise SystemExit(f"Pi's key: none for route {route}: refused, nothing sent")
    return {"type": "api_key", "key": key}


def pi_auth_path(agent):
    return os.path.join(agent, "auth.json")


def write_pi_auth(agent, route, credential, login):
    """The run's credential into the auth.json of the Pi agent folder `agent`, and nowhere else: whatever the arm's
    model starts inherits Pi's environment, and on macOS a process list can show it. Whoever writes it removes it
    (remove_pi_auth) when the arm is done."""
    stored = {PI_PROVIDER[route]: pi_credential(route, credential, login)}
    write_private(pi_auth_path(agent), json.dumps(stored).encode())


def remove_pi_auth(agent):
    """Deletes the agent folder's auth.json, if there is one."""
    try:
        os.remove(pi_auth_path(agent))
    except FileNotFoundError:
        pass


def own_env(login):
    """What the own client gets from the hand-off, for its environment only: Muse Code the measuring key as
    META_API_KEY (the lane Muse Code uses first); the others nothing (their login is in their state folder)."""
    return {"META_API_KEY": login.access} if login.client == "muse" else {}


def _iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat() if t else ""


def gateway_record(login, now=None):
    """The Provimux credential for the scratch gateway, as a dict, from an allow-list of fields: no refresh token."""
    now = time.time() if now is None else now
    if login.client == "codex":
        claims = jwt_claims(login.access)
        rec = {"type": "codex", "access_token": login.access, "refresh_token": "", "id_token": "",
               "account_id": login.account or "", "email": "", "expired": _iso(login.expires or claims.get("exp")),
               "last_refresh": _iso(now)}
        if login.plan:
            rec["plan_type"] = login.plan
    elif login.client == "claude":
        rec = {"type": "claude", "access_token": login.access, "refresh_token": "", "id_token": "", "email": "",
               "expired": _iso(login.expires), "last_refresh": _iso(now)}
    elif login.client == "muse":
        # the minted key only: no device token (`dca_token`), with which the scratch gateway could mint another key
        rec = {"type": "meta", "auth_kind": "oauth", "access_token": login.access, "api_key": login.access,
               "base_url": login.extra.get("base_url") or META_BASE_URL}
    else:
        rec = {"type": "devin", "api_key": login.access, "session_token": login.access, "auth_kind": "oauth"}
    for k in REFRESH_FIELDS + ("dca_token",):
        if rec.get(k):
            raise SystemExit("hand-off: a refresh token would reach the scratch gateway: refused")
    return rec


def gateway_credential(login, folder, now=None):
    """Writes the scratch gateway's one credential file (mode 600, created anew, never through a link) in its auth
    folder, reads it back and checks that no refresh token is in it. Returns the file's path."""
    rec = gateway_record(login, now)
    path = os.path.join(folder, f"{login.client}-parity.json")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f)
    with open(path) as f:
        back = json.load(f)
    if any(back.get(k) for k in REFRESH_FIELDS) or set(back) != set(rec):
        os.remove(path)
        raise SystemExit("hand-off: the scratch credential is not what was meant to be written: removed")
    return path
