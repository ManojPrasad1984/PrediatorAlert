"""Free app alarms (Web Push). The push itself is empty: it wakes the app, which asks the server
what happened, so nothing about a client's site passes through the phone maker's push service."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

# Only the browsers' own push services: a subscription is an address that a user hands us.
HOSTS = ("fcm.googleapis.com", "web.push.apple.com", ".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def allowed(endpoint: str) -> bool:
    u = urlparse(endpoint)
    host = u.hostname or ""
    try:
        port = u.port
    except ValueError:
        return False
    return u.scheme == "https" and port in (None, 443) and any(host == h or (h[0] == "." and host.endswith(h)) for h in HOSTS)


class Gone(Exception):
    """The browser no longer wants pushes."""


class Pusher:
    def __init__(self, private_pem: str, contact: str):
        self.key = serialization.load_pem_private_key(private_pem.encode(), None)
        self.contact = contact or "https://example.com"
        point = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.public = _b64(point)

    @staticmethod
    def new_key() -> str:
        return (
            ec.generate_private_key(ec.SECP256R1())
            .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            .decode()
        )

    def token(self, endpoint: str) -> str:
        u = urlparse(endpoint)
        claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": self.contact}
        body = ".".join(_b64(json.dumps(x, separators=(",", ":")).encode()) for x in ({"typ": "JWT", "alg": "ES256"}, claims))
        r, s = decode_dss_signature(self.key.sign(body.encode(), ec.ECDSA(hashes.SHA256())))
        return f"{body}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"

    def send(self, endpoint: str) -> None:
        if not allowed(endpoint):
            raise Gone
        headers = {"TTL": "600", "Urgency": "high", "Authorization": f"vapid t={self.token(endpoint)}, k={self.public}"}
        try:
            urllib.request.urlopen(urllib.request.Request(endpoint, data=b"", headers=headers, method="POST"), timeout=10).close()
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                raise Gone from None
            raise RuntimeError(f"Push service answered HTTP {exc.code}") from None
