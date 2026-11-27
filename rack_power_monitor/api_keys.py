from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from rack_power_monitor.config import ApiKeyConfig

_KEY_PREFIX = "rpm_"
_NAME_MAX = 80
_DESCRIPTION_MAX = 200


class ApiKeyError(Exception):
    """Caller-facing API key failure. The message is safe to return."""


class ApiKeyNotFound(ApiKeyError):
    """No stored key matches the requested id."""


def hash_api_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def extract_api_key(x_api_key: str | None, authorization: str | None) -> str:
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if authorization and authorization.strip():
        scheme, _, value = authorization.strip().partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
        raise ApiKeyError("Invalid API key")
    raise ApiKeyError("API key required")


def match_api_key(keys: list[ApiKeyConfig], token: str) -> ApiKeyConfig:
    digest = hash_api_key(token)
    matched: ApiKeyConfig | None = None
    for key in keys:
        if key.key_hash and hmac.compare_digest(key.key_hash, digest):
            matched = key
    if matched is None:
        raise ApiKeyError("Invalid API key")
    expires = _parse_datetime(matched.expires_at)
    if expires is None or expires <= datetime.now(timezone.utc):
        raise ApiKeyError("API key expired")
    return matched


def create_api_key(
    name: str,
    expires_at: str,
    description: str,
    existing: list[ApiKeyConfig],
) -> tuple[str, ApiKeyConfig]:
    clean_name = _clean_name(name)
    clean_description = _clean_description(description)
    expires = _require_future(expires_at)
    _require_unique_name(clean_name, existing)
    token = _KEY_PREFIX + secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc).isoformat()
    record = ApiKeyConfig(
        id=str(uuid.uuid4()),
        name=clean_name,
        description=clean_description,
        key_hash=hash_api_key(token),
        prefix=token[:12],
        created_at=now,
        expires_at=expires.isoformat(),
        last_used_at="",
    )
    return token, record


def update_api_key(
    keys: list[ApiKeyConfig],
    key_id: str,
    *,
    name: str | None = None,
    expires_at: str | None = None,
    description: str | None = None,
) -> list[ApiKeyConfig]:
    current = next((key for key in keys if key.id == key_id), None)
    if current is None:
        raise ApiKeyNotFound("API key not found")
    updated = ApiKeyConfig(
        id=current.id,
        name=current.name,
        description=current.description,
        key_hash=current.key_hash,
        prefix=current.prefix,
        created_at=current.created_at,
        expires_at=current.expires_at,
        last_used_at=current.last_used_at,
    )
    if name is not None:
        updated.name = _clean_name(name)
        _require_unique_name(updated.name, keys, ignore_id=key_id)
    if description is not None:
        updated.description = _clean_description(description)
    if expires_at is not None:
        updated.expires_at = _require_future(expires_at).isoformat()
    return [updated if key.id == key_id else key for key in keys]


def delete_api_key(keys: list[ApiKeyConfig], key_id: str) -> list[ApiKeyConfig]:
    if not any(key.id == key_id for key in keys):
        raise ApiKeyNotFound("API key not found")
    return [key for key in keys if key.id != key_id]


def public_api_key(key: ApiKeyConfig) -> dict[str, object]:
    expires = _parse_datetime(key.expires_at)
    expired = expires is None or expires <= datetime.now(timezone.utc)
    return {
        "id": key.id,
        "name": key.name,
        "description": key.description,
        "prefix": key.prefix,
        "created_at": key.created_at,
        "expires_at": key.expires_at,
        "last_used_at": key.last_used_at or None,
        "expired": expired,
    }


def _clean_name(name: str) -> str:
    clean = " ".join(name.split())
    if not clean:
        raise ApiKeyError("Name is required")
    if len(clean) > _NAME_MAX:
        raise ApiKeyError(f"Name must be {_NAME_MAX} characters or fewer")
    return clean


def _clean_description(description: str) -> str:
    clean = " ".join(description.split())
    if len(clean) > _DESCRIPTION_MAX:
        raise ApiKeyError(f"Description must be {_DESCRIPTION_MAX} characters or fewer")
    return clean


def _require_unique_name(
    name: str,
    existing: list[ApiKeyConfig],
    ignore_id: str | None = None,
) -> None:
    folded = name.casefold()
    for key in existing:
        if ignore_id and key.id == ignore_id:
            continue
        if key.name.casefold() == folded:
            raise ApiKeyError("An API key with this name already exists")


def _require_future(value: str) -> datetime:
    parsed = _parse_datetime(value)
    if parsed is None:
        raise ApiKeyError("Expiration date is required")
    if parsed <= datetime.now(timezone.utc):
        raise ApiKeyError("Expiration must be in the future")
    if parsed > datetime.now(timezone.utc) + timedelta(days=3650):
        raise ApiKeyError("Expiration must be within 10 years")
    return parsed


def _parse_datetime(value: str | None) -> datetime | None:
    if not value or not str(value).strip():
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)
