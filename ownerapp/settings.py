"""Server settings, all from environment variables named WATCHDOG_<NAME>."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

# Prices are proposals and not final. Change them with WATCHDOG_PLANS_JSON, no new version needed.
PLANS = [
    {"id": "basic", "name": "Basic", "price": 299, "cameras": 4, "alerts": 30, "for": "A home, a shop or a parked truck"},
    {"id": "intermediate", "name": "Intermediate", "price": 799, "cameras": 10, "alerts": 100, "for": "A farmhouse or a small resort"},
    {"id": "advance", "name": "Advance", "price": 2999, "cameras": 30, "alerts": 300, "for": "A large resort or a truck yard"},
]


@dataclass
class Settings:
    product_name: str = "WatchDog"  # working name
    public_url: str = ""  # start of the links in messages; found by itself on Azure Container Apps
    site_app_url: str = ""  # where a client downloads the site phone app
    store: str = "sqlite"  # sqlite (own server, tests) or cosmos (Azure free tier)
    sqlite_path: str = "data/ownerapp.db"
    cosmos_endpoint: str = ""
    cosmos_key: str = field(default="", repr=False)
    cosmos_database: str = "predatoralert"
    cosmos_container: str = "watchdog"
    signup_code: str = field(default="", repr=False)  # opens our own first account, once; customers then need an invitation. Empty = anyone may open an account
    plans_json: str = field(default="", repr=False)
    trial_plan: str = "intermediate"
    behind_proxy: bool = False  # trust the last X-Forwarded-For address
    heartbeat_seconds: int = 3600  # how often a site phone reports, so a free server can sleep in between
    report_seconds: int = 600  # the same for version 2 phones, which are missed after two reports
    wake_base: str = "https://ntfy.sh"  # free, content-free wake-up line to a version 2 phone; "off" = only by the clock
    silent_seconds: int = 3720  # no word from a phone for this long: the owner is told
    app_first_seconds: int = 60  # not a big animal: the free app alarm gets this head start
    confirm_seconds: int = 90  # then wait this long before the next contact
    rounds: int = 2
    group_seconds: int = 300  # repeats of the same sighting join the first alert
    late_seconds: int = 900  # older than this on arrival: messages, but no calls
    retention_days: int = 30
    retry_seconds: int = 10
    send_attempts: int = 3
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = field(default="", repr=False)
    smtp_from: str = ""
    twilio_account_sid: str = ""
    twilio_auth_token: str = field(default="", repr=False)
    twilio_from_number: str = ""
    twilio_whatsapp_from: str = ""
    twilio_channels: str = "call"  # which of call,sms,whatsapp really go out; the rest stay in test mode

    # Who sends mobile codes: messagecentral, twilio-verify, or our own text by call, sms or whatsapp. Empty = test mode.
    phone_codes: str = ""
    phone_codes_per_day: int = 200  # for all customers together, so that nobody can run up a bill
    messagecentral_customer: str = ""
    messagecentral_password: str = field(default="", repr=False)
    twilio_verify_service: str = ""

    def __post_init__(self) -> None:
        self.public_url = self.public_url.rstrip("/")
        self.plans = json.loads(self.plans_json) if self.plans_json else PLANS
        self.plan_by_id = {p["id"]: p for p in self.plans}
        if self.trial_plan not in self.plan_by_id:
            self.trial_plan = self.plans[0]["id"]
        if self.store not in ("sqlite", "cosmos"):
            raise ValueError("WATCHDOG_STORE must be sqlite or cosmos.")
        if self.store == "cosmos" and not (self.cosmos_endpoint and self.cosmos_key):
            raise ValueError("Set WATCHDOG_COSMOS_ENDPOINT and WATCHDOG_COSMOS_KEY for the cosmos store.")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ if env is None else env)
        kwargs: dict = {}
        for name, f in cls.__dataclass_fields__.items():
            value = env.get(f"WATCHDOG_{name.upper()}")
            if value:
                cast = {"int": int, "bool": lambda v: v.lower() in ("1", "true", "yes")}.get(str(f.type), str)
                kwargs[name] = cast(value)
        app, suffix = env.get("CONTAINER_APP_NAME"), env.get("CONTAINER_APP_ENV_DNS_SUFFIX")
        if app and suffix:  # set by Azure Container Apps
            kwargs.setdefault("public_url", f"https://{app}.{suffix}")
            kwargs.setdefault("behind_proxy", True)
        return cls(**kwargs)
