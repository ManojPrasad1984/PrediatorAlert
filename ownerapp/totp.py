"""The six-digit codes of authenticator apps (RFC 6238), so the second sign-in step costs nothing."""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[at:at + 4])[0] & 0x7FFFFFFF) % 10**6:06d}"


def match(secret: str, code: str, after: int = 0, now: float | None = None) -> int | None:
    """The time step this code belongs to, or None. A step up to `after` was used already and is refused.
    One step early or late is fine: phone clocks differ."""
    current = int((now or time.time()) // 30)
    for step in (current, current - 1, current + 1):
        if step > after and hmac.compare_digest(code_at(secret, step).encode(), code.encode()):
            return step
    return None


def address(secret: str, email: str, product: str) -> str:
    return f"otpauth://totp/{quote(product)}:{quote(email)}?secret={secret}&issuer={quote(product)}"
