from __future__ import annotations

import json
import secrets
from typing import Any, Dict
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from app.core.config import settings

LINKEDIN_OIDC_CONFIGURATION_URL = "https://www.linkedin.com/oauth/.well-known/openid-configuration"
LINKEDIN_PROFILE_DETAILS_URL = "https://api.linkedin.com/rest/identityMe"


def _fetch_json(url: str, *, method: str = "GET", data: bytes | None = None, headers: Dict[str, str] | None = None) -> Dict[str, Any]:
    request = Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)

    with urlopen(request, timeout=20) as response:
        payload = response.read()
    return json.loads(payload.decode("utf-8"))


def get_openid_configuration() -> Dict[str, Any]:
    return _fetch_json(LINKEDIN_OIDC_CONFIGURATION_URL)


def build_authorization_url(state: str) -> str:
    config = get_openid_configuration()
    params = urlencode(
        {
            "response_type": "code",
            "client_id": settings.LINKEDIN_CLIENT_ID,
            "redirect_uri": settings.LINKEDIN_REDIRECT_URI,
            "scope": settings.LINKEDIN_SCOPE,
            "state": state,
        }
    )
    return f"{config['authorization_endpoint']}?{params}"


def exchange_code_for_token(code: str) -> Dict[str, Any]:
    config = get_openid_configuration()
    payload = urlencode(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.LINKEDIN_REDIRECT_URI,
            "client_id": settings.LINKEDIN_CLIENT_ID,
            "client_secret": settings.LINKEDIN_CLIENT_SECRET,
        }
    ).encode("utf-8")
    return _fetch_json(
        config["token_endpoint"],
        method="POST",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def fetch_userinfo(access_token: str) -> Dict[str, Any]:
    config = get_openid_configuration()
    return _fetch_json(
        config["userinfo_endpoint"],
        headers={"Authorization": f"Bearer {access_token}"},
    )


def fetch_profile_details(access_token: str) -> Dict[str, Any]:
    return _fetch_json(
        LINKEDIN_PROFILE_DETAILS_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "LinkedIn-Version": settings.LINKEDIN_PROFILE_API_VERSION,
        },
    )


def build_state_token() -> str:
    return secrets.token_urlsafe(24)
