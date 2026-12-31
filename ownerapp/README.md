# WatchDog owner app

What the client uses: open an account, link the phone that stays at the site, switch cameras on and off,
choose who is called, answer alerts and pick a plan. The same server takes the reports of the site phones (`/v1`).

```
pip install -r requirements-ownerapp.txt
python -m ownerapp            # http://localhost:8080, data in data/ownerapp.db
```

`/demo` shows the app on made-up data. Tests: `python -m pytest tests/test_ownerapp.py`.

* **Settings** are environment variables, see `settings.py`: product name (`WATCHDOG_PRODUCT_NAME`), plans and prices
  (`WATCHDOG_PLANS_JSON`), providers. Azure: `deploy/azure/ownerapp.sh`.
* **Test mode:** calls, WhatsApp, SMS and email reach nobody until a provider is set. Payment is not connected: choosing a
  plan changes it and takes no money. App alarms (Web Push) are real and free.
* **Before real calls are switched on,** check that a contact's number belongs to someone who agreed to be called. Until
  then keep `WATCHDOG_SIGNUP_CODE` set, or a stranger could make the server call anybody.
* **One process only.** Locks are in memory, so never run two copies on one database.
* **A free server sleeps.** Phones report hourly, a job wakes the app hourly, and during an alert the app keeps itself awake.
* **Camera off** takes effect on the server at once; the phone keeps watching, so that switching on again leaves no gap.
* Font: Anek Latin, SIL Open Font License (`web/anek-OFL.txt`). Demo photos: see `deploy/demo/media/ATTRIBUTION.txt`
  (tiger: にほ, CC BY 2.0, cropped; the others: Nkhotakota and SWG camera traps, CDLA-Permissive-1.0, cropped).
