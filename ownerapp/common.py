"""What every part of the server shares."""

from __future__ import annotations

import hashlib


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
