"""HMAC session-cookie and Bearer API-key authentication helpers."""

from __future__ import annotations

import hashlib
import hmac
import time

from fastapi import Request

from p1_energy.config import Settings

SESSION_COOKIE_NAME = "p1_session"
SESSION_TTL_SEC = 90 * 24 * 3600

LOGIN_PAGE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Enter Network Password — P1 Energy 98</title>
  <style>
    * { box-sizing: border-box; border-radius: 0; }
    body {
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      padding: 16px; background: #008080; color: #000000;
      font-family: Tahoma, "Microsoft Sans Serif", "MS Sans Serif", Arial, sans-serif;
      font-size: 12px;
    }
    .win {
      width: 100%; max-width: 400px; background: #c0c0c0; padding: 3px;
      box-shadow: inset -1px -1px #0a0a0a, inset 1px 1px #ffffff,
                  inset -2px -2px #808080, inset 2px 2px #dfdfdf;
    }
    .titlebar {
      background: linear-gradient(90deg, #000080, #1084d0);
      color: #ffffff; font-weight: 700; font-size: 12px;
      padding: 3px 6px; display: flex; align-items: center; justify-content: space-between;
    }
    .tb-left { display: flex; align-items: center; gap: 6px; }
    .body { padding: 14px 16px 12px; display: flex; gap: 14px; align-items: flex-start; }
    .icon { flex-shrink: 0; margin-top: 2px; }
    .form-col { flex: 1; }
    p { margin: 0 0 12px; line-height: 1.4; }
    .field-row { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
    label { width: 68px; font-size: 12px; }
    input {
      flex: 1; padding: 3px 5px; background: #ffffff; color: #000000;
      border: 0; font-family: inherit; font-size: 12px; outline: none;
      box-shadow: inset -1px -1px #ffffff, inset 1px 1px #808080,
                  inset -2px -2px #dfdfdf, inset 2px 2px #0a0a0a;
    }
    .err {
      display: none; background: #ffffe1; border: 1px solid #800000; color: #800000;
      padding: 5px 8px; font-size: 11px; margin-bottom: 10px;
    }
    .btns { display: flex; justify-content: flex-end; gap: 8px; padding-top: 4px; }
    button {
      min-width: 76px; padding: 4px 12px; background: #c0c0c0; color: #000000;
      border: 0; font-family: inherit; font-size: 12px; cursor: pointer;
      box-shadow: inset -1px -1px #0a0a0a, inset 1px 1px #ffffff,
                  inset -2px -2px #808080, inset 2px 2px #dfdfdf;
    }
    button.default { outline: 1px solid #000000; outline-offset: -1px; font-weight: 700; }
    button:active {
      box-shadow: inset -1px -1px #ffffff, inset 1px 1px #0a0a0a,
                  inset -2px -2px #dfdfdf, inset 2px 2px #808080;
      padding: 5px 11px 3px 13px;
    }
  </style>
</head>
<body>
  <div class="win" role="dialog" aria-labelledby="dlg-title">
    <div class="titlebar">
      <div class="tb-left">
        <svg width="14" height="14" viewBox="0 0 16 16" shape-rendering="crispEdges">
          <rect x="1" y="1" width="14" height="14" fill="#c0c0c0" stroke="#000"/>
          <rect x="3" y="3" width="10" height="5" fill="#008080"/>
          <rect x="5" y="10" width="6" height="3" fill="#ffff00"/>
        </svg>
        <span id="dlg-title">Enter Network Password</span>
      </div>
    </div>
    <div class="body">
      <svg class="icon" width="32" height="32" viewBox="0 0 32 32" shape-rendering="crispEdges">
        <rect x="2" y="10" width="12" height="12" fill="#ffff00" stroke="#000" stroke-width="2"/>
        <rect x="5" y="14" width="4" height="4" fill="#008080"/>
        <rect x="14" y="14" width="16" height="4" fill="#ffff00" stroke="#000" stroke-width="1.5"/>
        <rect x="22" y="18" width="3" height="5" fill="#ffff00" stroke="#000" stroke-width="1"/>
        <rect x="26" y="18" width="3" height="6" fill="#ffff00" stroke="#000" stroke-width="1"/>
      </svg>
      <div class="form-col">
        <p>
          Type your password to access <strong>P1 Energy 98</strong>
          (NL Dynamic vs Contract Monitor).
        </p>
        <div class="err" id="err">Access denied: incorrect password.</div>
        <form id="login-form">
          <div class="field-row">
            <label for="pw">Password:</label>
            <input id="pw" type="password" autocomplete="current-password" required autofocus />
          </div>
          <div class="btns">
            <button type="submit" class="default">OK</button>
          </div>
        </form>
      </div>
    </div>
  </div>
  <script>
    const form = document.getElementById("login-form");
    const err = document.getElementById("err");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      err.style.display = "none";
      const password = document.getElementById("pw").value;
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      if (res.ok) {
        window.location.href = "/";
      } else {
        err.style.display = "block";
      }
    });
  </script>
</body>
</html>
"""


def _signing_key(settings: Settings) -> bytes:
    raw = settings.session_secret or settings.dashboard_password or settings.ingest_api_key
    return raw.encode("utf-8")


def create_session_token(settings: Settings, now_ts: int | None = None) -> str:
    exp = (now_ts if now_ts is not None else int(time.time())) + SESSION_TTL_SEC
    payload = str(exp)
    sig = hmac.new(_signing_key(settings), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str | None, settings: Settings, now_ts: int | None = None) -> bool:
    if not token or "." not in token:
        return False
    parts = token.split(".", 1)
    if len(parts) != 2:
        return False
    payload, sig = parts
    if not payload.isdigit():
        return False
    exp = int(payload)
    now = now_ts if now_ts is not None else int(time.time())
    if exp < now:
        return False
    expected = hmac.new(_signing_key(settings), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def verify_password(password: str, settings: Settings) -> bool:
    if not settings.dashboard_password or not password:
        return False
    return hmac.compare_digest(password, settings.dashboard_password)


def verify_bearer(auth_header: str | None, settings: Settings) -> bool:
    if not auth_header or not auth_header.startswith("Bearer "):
        return False
    token = auth_header[7:].strip()
    if not token:
        return False
    if settings.ingest_api_key and hmac.compare_digest(token, settings.ingest_api_key):
        return True
    if settings.dashboard_password and hmac.compare_digest(token, settings.dashboard_password):
        return True
    return False


def is_https_request(request: Request) -> bool:
    xf_proto = request.headers.get("x-forwarded-proto", "")
    if xf_proto:
        return xf_proto.split(",")[0].strip().lower() == "https"
    return request.url.scheme == "https"


def is_authenticated(request: Request, settings: Settings) -> bool:
    if not settings.auth_enabled:
        return True
    if verify_bearer(request.headers.get("authorization"), settings):
        return True
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    return verify_session_token(cookie_token, settings)
