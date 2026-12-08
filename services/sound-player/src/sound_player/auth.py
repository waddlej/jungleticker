import logging
from typing import Any

import httpx
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from sound_player.config import settings

logger = logging.getLogger("sound_player.auth")

GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"

router = APIRouter(prefix="/auth", tags=["auth"])

oauth = OAuth()
oauth.register(
    name="google",
    client_id=settings.google_client_id,
    client_secret=settings.google_client_secret,
    server_metadata_url=GOOGLE_METADATA_URL,
    client_kwargs={
        "scope": "openid email profile",
        "code_challenge_method": "S256",
    },
)


def _resolve_redirect_uri(request: Request) -> str:
    if settings.oauth_redirect_uri:
        return settings.oauth_redirect_uri
    return str(request.url_for("auth_callback"))


@router.get("/login")
async def auth_login(request: Request):
    if not settings.oauth_enabled:
        return RedirectResponse(url="/", status_code=302)

    redirect_uri = _resolve_redirect_uri(request)
    return await oauth.google.authorize_redirect(
        request,
        redirect_uri,
        prompt="select_account",
    )


@router.get("/callback", name="auth_callback")
async def auth_callback(request: Request):
    if not settings.oauth_enabled:
        return RedirectResponse(url="/", status_code=302)

    try:
        token = await oauth.google.authorize_access_token(request)
    except OAuthError as exc:
        logger.warning("Google OAuth2 callback error: %s", exc.description or exc.error)
        raise HTTPException(
            status_code=400, detail=f"OAuth2 error: {exc.error}"
        ) from exc
    except httpx.HTTPError as exc:
        logger.warning("Google OAuth2 request failed: %s", exc)
        raise HTTPException(
            status_code=502, detail="Failed to reach Google OAuth2 service"
        ) from exc

    userinfo: dict[str, Any] | None = token.get("userinfo")
    if not userinfo:
        try:
            userinfo = await oauth.google.userinfo(token=token)
        except (OAuthError, httpx.HTTPError) as exc:
            logger.warning("Failed to fetch Google userinfo: %s", exc)
            raise HTTPException(
                status_code=401, detail="Failed to fetch user profile"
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
