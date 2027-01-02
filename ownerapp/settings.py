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
    guide_url: str = ""  # a guide for customers, linked on the help page
    store: str = "sqlite"  # sqlite (own server, tests) or cosmos (Azure free tier)
    sqlite_path: str = "data/ownerapp.db"
    cosmos_endpoint: str = ""
    cosmos_key: str = field(default="", repr=False)
    cosmos_database: str = "predatoralert"
    cosmos_container: str = "watchdog"
    signup_code: str = field(default="", repr=False)  # opens the super admin at /admin, once. Empty = nobody checks who opens an account, for tests
    open_signup: str = "yes"  # anyone opens an account with a code to their email; "" = only with an invitation
    signups_per_day: int = 50  # new accounts that are asked for, so that nobody uses up our emails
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
    twilio_wa_alert: str = ""  # approved content templates (HX...), one for each kind of message
    twilio_wa_message: str = ""
    twilio_wa_code: str = ""
    # Which provider each way uses. Empty = test mode.
    call_provider: str = ""  # twilio, exotel
    sms_provider: str = ""  # twilio, exotel
    whatsapp_provider: str = ""  # twilio, meta
    telegram_token: str = field(default="", repr=False)  # free: calls itself ready once the bot is known
    exotel_host: str = "api.exotel.com"
    exotel_sid: str = ""
    exotel_key: str = field(default="", repr=False)
    exotel_token: str = field(default="", repr=False)
    exotel_from_number: str = ""
    exotel_flow: str = ""
    exotel_sms_from: str = ""
    dlt_entity: str = ""
    dlt_alert: str = ""
    dlt_message: str = ""
    dlt_code: str = ""
    meta_version: str = "v26.0"
    meta_phone_id: str = ""
    meta_token: str = field(default="", repr=False)
    meta_wa_language: str = "en"
    meta_wa_alert: str = ""
    meta_wa_message: str = ""
    meta_wa_code: str = ""
    # In India an SMS must be word for word the approved template.
    sms_alert: str = "{product}: {what} at {place}, {time}. See and answer: {link}"
    sms_message: str = "{product}, {place}: {text}"
    sms_code: str = "{code} is your {product} code. It ends in 10 minutes. Never give it to anyone."
    # Payment: test (plans change freely, no money moves) or razorpay
    payments: str = "test"
    razorpay_key_id: str = ""
    razorpay_key_secret: str = field(default="", repr=False)
    razorpay_webhook_secret: str = field(default="", repr=False)
    trial_days: int = 30  # counted only once payment is switched on
    grace_days: int = 7  # after an unpaid month, before calls, SMS and WhatsApp stop; free alerts never stop
    business_name: str = ""
    gstin: str = ""
    gst_percent: int = 0  # added to the plan prices
    # What one message costs us, in rupees, for the forecast. Empty = not known.
    cost_call: str = ""
    cost_sms: str = ""
    cost_whatsapp: str = ""
    cost_code: str = ""
    config_key: str = field(default="", repr=False)  # locks the keys that are saved on the operator page

    # Who sends mobile codes: telegram (free), messagecentral, twilio-verify, or our own text by call, sms or whatsapp. Empty = test mode.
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
