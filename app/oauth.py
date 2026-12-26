"""Sign-in for MCP connectors (OAuth with PKCE); the person approves with the app password.

Client registration, code and token checks are handled by the MCP library; this stores them.
Only hashes of tokens are written to disk.
"""
import hashlib, hmac, html, json, os, secrets, threading, time
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizeError, RefreshToken,
                                      RegistrationError, TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from . import config

SCOPE = "mockups"
ACCESS_SECONDS, REFRESH_SECONDS = 3600, 30 * 86400
_lock = threading.Lock()
_pending: dict = {}   # consent screens waiting for the password
_codes: dict = {}


def _load():
    try:
        return json.loads((config.DATA / "oauth.json").read_text())
    except (FileNotFoundError, ValueError):
        return {"clients": {}, "tokens": {}}


def _save(data):
    now = time.time()
    data["tokens"] = {k: v for k, v in data["tokens"].items() if v["exp"] > now}
    fd = os.open(config.DATA / "oauth.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)


def _hash(value: str) -> str:
    # keyed with the password, so changing it signs every connector out
    return hmac.new(config.ADMIN_PASSWORD.encode(), value.encode(), hashlib.sha256).hexdigest()


def _issue(client_id: str, scopes: list[str]) -> OAuthToken:
    access, refresh, pair = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_hex(8)
    with _lock:
        data = _load()
        for token, kind, seconds in ((access, "access", ACCESS_SECONDS), (refresh, "refresh", REFRESH_SECONDS)):
            data["tokens"][_hash(token)] = {"kind": kind, "client": client_id, "scopes": scopes, "pair": pair,
                                            "exp": int(time.time()) + seconds}
        _save(data)
    return OAuthToken(access_token=access, refresh_token=refresh, expires_in=ACCESS_SECONDS, scope=" ".join(scopes))


def _find(token: str, kind: str):
    row = _load()["tokens"].get(_hash(token))
    return row if row and row["kind"] == kind and row["exp"] > time.time() else None


def _drop_pair(pair: str):
    with _lock:
        data = _load()
        data["tokens"] = {k: v for k, v in data["tokens"].items() if v["pair"] != pair}
        _save(data)


def access_ok(token: str) -> bool:
    return bool(token) and _find(token, "access") is not None


class Provider:
    async def get_client(self, client_id):
        row = _load()["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(row) if row else None

    async def register_client(self, client_info):
        for uri in client_info.redirect_uris or []:
            if uri.scheme != "https" and uri.host not in ("localhost", "127.0.0.1"):
                raise RegistrationError("invalid_redirect_uri", "Redirect addresses must use https.")
        with _lock:
            data = _load()
            # anyone can register, so keep only the newest 100 (in-use ones included)
            keep = list(data["clients"].items())[-99:]
            data["clients"] = dict(keep + [(client_info.client_id, client_info.model_dump(mode="json"))])
            _save(data)

    async def authorize(self, client, params):
        now = time.time()
        for key in [k for k, v in _pending.items() if v["exp"] < now]:
            _pending.pop(key, None)
        if len(_pending) >= 200:
            raise AuthorizeError("temporarily_unavailable", "Too many sign-ins waiting.")
        key = secrets.token_urlsafe(24)
        _pending[key] = {"client": client, "params": params, "exp": now + 600}
        return f"{config.PUBLIC_URL}/oauth/consent?req={key}"

    async def load_authorization_code(self, client, authorization_code):
        code = _codes.get(authorization_code)
        return code if code and code.client_id == client.client_id and code.expires_at > time.time() else None

    async def exchange_authorization_code(self, client, authorization_code):
        if _codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "Code already used.")
        return _issue(client.client_id, authorization_code.scopes)

    async def load_refresh_token(self, client, refresh_token):
        row = _find(refresh_token, "refresh")
        if not row or row["client"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=row["client"], scopes=row["scopes"], expires_at=row["exp"])

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        row = _find(refresh_token.token, "refresh")
        if not row:
            raise TokenError("invalid_grant", "Sign in again.")
        _drop_pair(row["pair"])
        return _issue(client.client_id, scopes or row["scopes"])

    async def load_access_token(self, token):
        row = _find(token, "access")
        return AccessToken(token=token, client_id=row["client"], scopes=row["scopes"], expires_at=row["exp"]) if row else None

    async def revoke_token(self, token):
        row = _load()["tokens"].get(_hash(token.token))
        if row:
            _drop_pair(row["pair"])


def consent_page(req: str, error: str = ""):
    item = _pending.get(req)
    if not item or item["exp"] < time.time():
        return None
    name = html.escape(item["client"].client_name or "An application")
    host = html.escape(item["params"].redirect_uri.host or "")
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Allow access</title>
<link rel="stylesheet" href="/style.css">
<main class="consent"><section class="card narrow"><h2>Allow access to Mockup Engine?</h2>
<p><b>{name}</b> wants to create and read mockups. You will be sent back to <b>{host}</b>.</p>
<p class="muted">Only continue if you started this yourself.</p>
<form method="post" action="/oauth/consent"><input type="hidden" name="req" value="{html.escape(req)}">
<label>App password <input type="password" name="password" required autofocus></label>
<p class="error">{html.escape(error)}</p><button class="primary">Allow</button></form></section></main></html>"""


def approve(req: str) -> str:
    """Password was correct: hand a one-time code back to the application."""
    item = _pending.pop(req)
    params, code = item["params"], secrets.token_urlsafe(32)
    _codes[code] = AuthorizationCode(
        code=code, scopes=params.scopes or [SCOPE], expires_at=time.time() + 120, client_id=item["client"].client_id,
        code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
        redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=params.resource)
    return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)
