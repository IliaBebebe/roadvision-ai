import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Engine

from backend.errors import ApiError
from backend.tables import upload_devices

KEY_PATTERN = r"^[0-9a-f]{64}$"
DEVICE_KEY = re.compile(r"rv1\.([0-9a-f-]{36})\.([0-9a-f]{64})")


def key_hash(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def create_invite(engine: Engine, ttl: timedelta = timedelta(days=30)) -> tuple[UUID, str]:
    device_id = uuid4()
    invite = secrets.token_hex(32)
    with engine.begin() as connection:
        connection.execute(insert(upload_devices).values(
            id=device_id, invite_hash=key_hash(invite), expires_at=datetime.now(UTC) + ttl,
        ))
    return device_id, invite


def enroll_device(engine: Engine, invite: str, key: str) -> UUID:
    digest = key_hash(key)
    with engine.begin() as connection:
        device = connection.execute(select(upload_devices, func.now().label("now")).where(
            upload_devices.c.invite_hash == key_hash(invite),
        ).with_for_update()).mappings().one_or_none()
        if device is None or device["revoked_at"] is not None:
            raise ApiError(403, "invite_invalid", "Приглашение недействительно.")
        if device["key_hash"] is not None:
            if not secrets.compare_digest(device["key_hash"], digest):
                raise ApiError(409, "invite_used", "Этот APK уже активирован на другом телефоне.")
        elif device["expires_at"] <= device["now"]:
            raise ApiError(403, "invite_expired", "Срок приглашения истёк.")
        else:
            connection.execute(update(upload_devices).where(upload_devices.c.id == device["id"]).values(key_hash=digest))
        return device["id"]


def identify_device(engine: Engine, token: str) -> UUID | None:
    parsed = DEVICE_KEY.fullmatch(token)
    if parsed is None:
        return None
    try:
        device_id = UUID(parsed[1])
    except ValueError:
        return None
    with engine.connect() as connection:
        digest = connection.scalar(select(upload_devices.c.key_hash).where(
            upload_devices.c.id == device_id, upload_devices.c.revoked_at.is_(None),
        ))
    return device_id if digest and secrets.compare_digest(digest, key_hash(parsed[2])) else None
