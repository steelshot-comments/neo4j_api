import base64
import hashlib
import hmac
import json
import os
import time
from fastapi import Header, HTTPException


def _get_secret() -> str:
    return os.getenv("JWT_SECRET_KEY") or os.getenv("SECRET_KEY") or ""


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def verify_jwt_token(token: str) -> dict:
    secret = _get_secret()
    if not secret:
        raise HTTPException(status_code=500, detail="Server JWT secret is not configured")

    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Invalid token format")

    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        if header.get("alg") != "HS256":
            raise HTTPException(status_code=401, detail="Unsupported token algorithm")

        signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
        expected_sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            raise HTTPException(status_code=401, detail="Invalid token signature")

        payload = json.loads(_b64url_decode(payload_b64))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid token")

    exp = payload.get("exp")
    if exp is None or float(exp) < time.time():
        raise HTTPException(status_code=401, detail="Token expired")

    if "uid" not in payload or "sub" not in payload:
        raise HTTPException(status_code=401, detail="Token missing required claims")

    return payload


def require_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return verify_jwt_token(token)


def require_user_or_internal(
    authorization: str | None = Header(default=None),
    x_internal_key: str | None = Header(default=None),
) -> dict:
    internal_key = os.getenv("INTERNAL_API_KEY") or ""
    if internal_key and x_internal_key and hmac.compare_digest(x_internal_key, internal_key):
        return {"internal": True}
    return require_user(authorization)
