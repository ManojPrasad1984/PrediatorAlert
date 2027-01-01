"""What every part of the server shares."""

from __future__ import annotations

import hashlib
import hmac
import os
import re


class Problem(Exception):
    """Something the person can put right. The text is shown to them."""

    def __init__(self, text: str, status: int = 422, **extra):
        super().__init__(text)
        self.status = status
        self.extra = extra  # goes into the answer, for the app to act on


class NotFound(Problem):
    def __init__(self):
        super().__init__("Not found.", 404)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def acct(account_id: str) -> str:
    return f"a:{account_id}"


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    got = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"{salt.hex()}${got.hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, want = stored.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(got.hex(), want)


EMAIL = r"[^@\s]+@[^@\s]+\.[^@\s]+"


def clean_phone(text: str) -> str:
    """+91 form, or empty when it is not a mobile number."""
    phone = re.sub(r"[\s()-]", "", text)
    if re.fullmatch(r"0?[6-9]\d{9}", phone, re.ASCII):
        phone = "+91" + phone[-10:]
    return phone if re.fullmatch(r"\+[1-9]\d{7,14}", phone, re.ASCII) else ""
