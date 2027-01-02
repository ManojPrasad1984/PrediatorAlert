"""The super admin: one account for running the business, apart from every customer account.

It has a user name instead of an email, its own sign-in page (/admin) and cookie, and no sites. It always needs the
authenticator app. There is no default password: the one-time setup code of the server opens it, and the same code never
opens a second one. Ways back: any two of password, authenticator and recovery code. If all is lost, whoever controls
Azure gives the server a new setup code (NEW_CODE=1 bash ownerapp.sh), which opens a new admin in place of the old one.
"""

from __future__ import annotations

import hmac
import re
import secrets
import time

from ownerapp import totp
from ownerapp.codes import recovery_hash
from ownerapp.common import EMAIL, NotFound, Problem, acct, check_password, clean_phone, digest, hash_password

ADMIN_SECONDS = 12 * 3600  # a working day, then it must sign in again
MIN_ADMIN_PASSWORD = 12
_DUMMY = hash_password("nobody")


class SuperAdmin:
    """Part of Service."""

    def _retire_staff(self) -> None:
        """Until 2027-01-01 the business area hung on a customer account. That one is now a plain account, free of charge."""
        old = self.store.get("system", "staff")
        if not old:
            return
        account = self.store.get(acct(old["account"]), "account")
        if account:
            account.pop("staff", None)
            self.store.put(acct(old["account"]), {**account, "free": True})
        self.store.put("system", {"id": "house", "account": old["account"]})
        self.store.delete("system", "staff")

    def _admin(self, account_id: str) -> dict:
        account = self._account(account_id)
        if not account.get("admin"):
            raise NotFound
        return account

    def _admin_now(self) -> dict:
        return self.store.get("system", "admin") or {}

    def needs_setup(self) -> bool:
        """True until the server's setup code has opened an admin. A new code on the server opens the setup again."""
        return bool(self.cfg.signup_code) and not hmac.compare_digest(self._admin_now().get("code", ""), digest(self.cfg.signup_code))

    # ---------------------------------------------------------------- setting up
    def admin_begin(self, code: str, username: str, password: str) -> dict:
        """First half: everything but the authenticator is checked, and nothing is stored."""
        self._check_admin_setup(code, username, password)
        return self._new_secret(username)

    def _new_secret(self, username: str) -> dict:
        secret = totp.new_secret()
        return {"secret": secret, "url": totp.address(secret, username.strip().lower(), f"{self.cfg.product_name} admin")}

    def _check_admin_setup(self, code: str, username: str, password: str) -> None:
        if not self.needs_setup() or not hmac.compare_digest(code.strip().encode(), self.cfg.signup_code.encode()):
            raise Problem("This setup code is not right, or it was used already.", 403)
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,40}", username.strip()):
            raise Problem("Use 3 to 40 letters, digits, dots or dashes for the user name.")
        self._check_admin_password(password, username)

    @staticmethod
    def _check_admin_password(password: str, username: str) -> None:
        if len(password) < MIN_ADMIN_PASSWORD:
            raise Problem(f"Use at least {MIN_ADMIN_PASSWORD} characters for the password.")
        if username.strip().lower() in password.lower():
            raise Problem("The password must not contain the user name.")

    @staticmethod
    def _enrol(secret: str, code: str) -> dict:
        """Only a working code switches an authenticator on, so nobody locks themselves out."""
        step = totp.match(secret, re.sub(r"\s", "", code)) if re.fullmatch(r"[A-Z2-7]{32}", secret) else None
        if not step:
            raise Problem("That code is not right. Check that the authenticator app shows this account, and try the next code.")
        return {"totp": secret, "totp_step": step}

    def admin_create(self, code: str, username: str, password: str, secret: str, otp: str, device: str = "") -> tuple[str, str]:
        """Returns (session token, recovery code)."""
        with self._locks["admin"]:
            self._check_admin_setup(code, username, password)
            second = self._enrol(secret, otp)
            old, account_id, recovery = self._admin_now(), secrets.token_hex(8), self._recovery()
            house = self.store.get("system", "house")
            mine = (house and self.store.get(acct(house["account"]), "account")) or {}
            name = username.strip().lower()
            self.store.put(acct(account_id), {
                "id": "account", "admin": True, "name": name, "username": name, "password": hash_password(password), "recovery": recovery_hash(recovery),
                "created": time.time(), "failed": 0, "locked_until": 0, "email": mine.get("email", ""), "phone": mine.get("phone", ""), **second,
            })
            self.store.put("system", {"id": "admin", "account": account_id, "code": digest(self.cfg.signup_code)})
            if old:
                self.store.drop(acct(old["account"]))
        self.deed(account_id, "admin account opened")
        return self._admin_session(account_id, device), recovery

    def _admin_session(self, account_id: str, device: str) -> str:
        return self._new_session(account_id, device, recent=True, admin=True)[0]

    # ---------------------------------------------------------------- signing in
    def _admin_try(self, username: str, right, wrong: Problem) -> tuple[str, dict]:
        """Runs `right(account)`. Five tries for which it says no lock the account for 15 minutes. It may also raise,
        for what the person just has to type next. Holds no lock afterwards."""
        now_admin = self._admin_now()
        account_id = now_admin.get("account", "")
        with self._locks[account_id or "admin"]:
            account = self.store.get(acct(account_id), "account") if account_id else None
            if not account or not hmac.compare_digest(account["username"].encode(), username.strip().lower().encode()):
                check_password("x", _DUMMY)
                raise wrong
            now = time.time()
            if now < account["locked_until"]:
                raise wrong
            if not right(account):
                account["failed"] += 1
                if account["failed"] >= 5:
                    account.update(failed=0, locked_until=now + 900)
                    self._tell(account["email"], "admin sign-in locked", "Somebody typed wrong sign-in data for the admin account five times. It is locked for 15 minutes.", theirs=False)
                self.store.put(acct(account_id), account)
                raise wrong
            account.update(failed=0)
            self.store.put(acct(account_id), account)
        return account_id, account

    @staticmethod
    def _otp(account: dict, code: str) -> bool:
        step = totp.match(account["totp"], re.sub(r"\s", "", code), account["totp_step"])
        if step:
            account["totp_step"] = step
        return bool(step)

    def admin_login(self, username: str, password: str, code: str, device: str = "") -> str:
        """Everything is asked at once, and the answer does not say which part was wrong."""
        wrong = Problem("User name, password or code is not right. After 5 wrong tries the account is locked for 15 minutes.", 401)
        account_id, account = self._admin_try(username, lambda a: check_password(password, a["password"]) and self._otp(a, code), wrong)
        self._tell(account["email"], "admin signed in", f"The admin account was opened on: {device or 'unknown device'}. This was not you? Change its password at once.", theirs=False)
        return self._admin_session(account_id, device)

    def admin_new_password(self, username: str, recovery: str, code: str, password: str, device: str = "") -> tuple[str, str]:
        """Password lost: recovery code and authenticator. Returns (session token, new recovery code)."""
        self._check_admin_password(password, username)
        fresh = self._recovery()

        def right(a: dict) -> bool:
            if not hmac.compare_digest(a["recovery"], recovery_hash(recovery)) or not self._otp(a, code):
                return False
            a.update(password=hash_password(password), recovery=recovery_hash(fresh))
            return True

        return self._rescued(username, right, "a new password was set", device), fresh

    def admin_new_phone(self, username: str, recovery: str, password: str, secret: str = "", code: str = "", device: str = "") -> dict:
        """Authenticator lost: password and recovery code. First call gives the new key, the second switches it on."""
        fresh = self._recovery()

        def right(a: dict) -> bool:
            if not hmac.compare_digest(a["recovery"], recovery_hash(recovery)) or not check_password(password, a["password"]):
                return False
            if secret:
                a.update(self._enrol(secret, code), recovery=recovery_hash(fresh))
            return True

        if secret:
            return {"token": self._rescued(username, right, "a new authenticator was set up", device), "recovery": fresh}
        self._admin_try(username, right, self._rescue_wrong())
        return self._new_secret(username)

    @staticmethod
    def _rescue_wrong() -> Problem:
        return Problem("Something in this is not right. After 5 wrong tries the account is locked for 15 minutes.", 401)

    def _rescued(self, username: str, right, what: str, device: str) -> str:
        account_id, account = self._admin_try(username, right, self._rescue_wrong())
        self._end_sessions(account_id)
        self.deed(account_id, what)
        self._tell(account["email"], f"admin: {what}", f"With the recovery code, {what} for the admin account. All its devices were signed out.", theirs=False)
        return self._admin_session(account_id, device)

    # ---------------------------------------------------------------- its own profile
    def admin_state(self, account_id: str, sid: str) -> dict:
        a = self._admin(account_id)
        return {"now": time.time(), "admin": True, "account": {"name": a["username"], "email": a["email"], "phone": a["phone"], "created": a["created"]}, "ready": self.ready(), "sessions": self.sessions(account_id, sid)}

    def admin_edit(self, account_id: str, email: str, phone: str) -> None:
        """Where test messages and security notes go. Nobody signs in with them."""
        email, mobile = email.strip().lower(), clean_phone(phone)
        if email and not re.fullmatch(EMAIL, email):
            raise Problem("Please enter a valid email address.")
        if phone.strip() and not mobile:
            raise Problem("Please enter a 10-digit mobile number, or one that starts with + and the country code.")
        with self._locks[account_id]:
            a = self._admin(account_id)
            self.store.put(acct(account_id), {**a, "email": email, "phone": mobile})

    def admin_change_password(self, account_id: str, sid: str, old: str, new: str) -> None:
        with self._locks[account_id]:
            a = self._admin(account_id)
            self._check_admin_password(new, a["username"])
            if not check_password(old, a["password"]):
                raise Problem("Your present password is not right.")
            self.store.put(acct(account_id), {**a, "password": hash_password(new)})
            self._end_sessions(account_id, keep=sid)
        self.deed(account_id, "admin password changed")
        self._tell(a["email"], "admin password changed", "The password of the admin account was changed.", theirs=False)

    def admin_recovery(self, account_id: str) -> str:
        code = self._recovery()
        with self._locks[account_id]:
            self.store.put(acct(account_id), {**self._admin(account_id), "recovery": recovery_hash(code)})
        self.deed(account_id, "new recovery code")
        return code

    def admin_authenticator(self, account_id: str, secret: str = "", code: str = "") -> dict:
        """A new phone for the codes. Without a secret it makes one; with a right code it replaces the old one."""
        a = self._admin(account_id)
        if not secret:
            return self._new_secret(a["username"])
        with self._locks[account_id]:
            self.store.put(acct(account_id), {**self._admin(account_id), **self._enrol(secret, code)})
        self.deed(account_id, "new authenticator")
        return {}
