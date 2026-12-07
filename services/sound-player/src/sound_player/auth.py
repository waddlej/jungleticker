import hmac
import logging
import secrets
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from sound_player.config import settings

logger = logging.getLogger("sound_player.auth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

router = APIRouter(prefix="/auth", tags=["auth"])


def _resolve_redirect_uri(request: Request) -> str:
    if settings.oauth_redirect_uri:
        return settings.oauth_redirect_uri
    return str(request.url_for("auth_callback"))


@router.get("/login")
def auth_login(request: Request):
    if not settings.oauth_enabled:
        return RedirectResponse(url="/", status_code=302)

    state_token = secrets.token_urlsafe(24)
    request.session["oauth_state"] = state_token

    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": _resolve_redirect_uri(request),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state_token,
        "prompt": "select_account",
    }
    return RedirectResponse(
        url=f"{GOOGLE_AUTH_URL}?{urlencode(params)}", status_code=302
    )


@router.get("/callback", name="auth_callback")
async def auth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    if not settings.oauth_enabled:
        return RedirectResponse(url="/", status_code=302)

    if error:
        raise HTTPException(status_code=400, detail=f"OAuth2 error: {error}")

    expected_state = request.session.pop("oauth_state", None)
    if (
        not code
        or not state
        or not expected_state
        or not hmac.compare_digest(state, expected_state)
    ):
        raise HTTPException(status_code=400, detail="Invalid OAuth2 state")

    try:
        async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
            token_resp = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret,
                    "redirect_uri": _resolve_redirect_uri(request),
                    "grant_type": "authorization_code",
                },
            )
            if token_resp.status_code != 200:
                logger.warning("Google token exchange failed: %s", token_resp.text)
                raise HTTPException(
                    status_code=401, detail="Failed to exchange OAuth2 code"
                )
            access_token = token_resp.json().get("access_token")
            if not access_token:
                raise HTTPException(status_code=401, detail="Missing access_token")

            user_resp = await client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if user_resp.status_code != 200:
                raise HTTPException(
                    status_code=401, detail="Failed to fetch user profile"
                )
            userinfo = user_resp.json()
    except httpx.HTTPError as exc:
        logger.warning("Google OAuth2 request failed: %s", exc)
        raise HTTPException(
            status_code=502, detail="Failed to reach Google OAuth2 service"
        ) from exc

    email = (userinfo.get("email") or "").strip().lower()
    if not email or not userinfo.get("email_verified", False):
        raise HTTPException(status_code=403, detail="Verified email required")

    if settings.allowed_emails and email not in settings.allowed_emails:
        logger.warning("Rejected unauthorized login for %s", email)
        raise HTTPException(status_code=403, detail=f"Access denied for {email}")

    request.session["user"] = {
        "email": email,
        "name": userinfo.get("name") or email,
    }
    logger.info("Authenticated user %s", email)
    return RedirectResponse(url="/", status_code=302)


@router.get("/logout")
def auth_logout(request: Request):
    request.session.clear()
    if not settings.oauth_enabled:
        return RedirectResponse(url="/", status_code=302)
    return HTMLResponse(
        """
        <!doctype html>
        <html>
          <body style="font-family:system-ui;background:#020617;color:#e2e8f0;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;">
            <div style="text-align:center;">
              <h2>Signed out of JungleTicker</h2>
              <p><a href="/auth/login" style="color:#34d399;font-weight:600;">Sign in with Google</a></p>
            </div>
          </body>
        </html>
        """
    )


@router.get("/me")
def auth_me(request: Request) -> dict[str, Any]:
    return {
        "oauth_enabled": settings.oauth_enabled,
        "user": request.session.get("user"),
    }
