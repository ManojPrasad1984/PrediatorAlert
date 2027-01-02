# WatchDog owner app

What the client uses: open an account, link the phone that stays at the site, switch cameras on and off,
choose who is called, answer alerts and pick a plan. The same server takes the reports of the site phones (`/v1`).

```
pip install -r requirements-ownerapp.txt
python -m ownerapp            # http://localhost:8080, data in data/ownerapp.db
```

`/demo` shows the app on made-up data. Tests: `python -m pytest tests/test_ownerapp.py`.

* **Super admin** (`superadmin.py`, page `/admin`): one account for the business, apart from all customers, with a user name, a
  password and always an authenticator code, own cookie, 12 hours. The server's setup code opens it once; there is no default.
  Ways back: two of password, authenticator and recovery code, or `NEW_CODE=1 bash ownerapp.sh`, which makes a new setup
  code for a new admin in place of the old one. Before 2027-01-01 a customer account had this role (`staff`); the server turns
  that one into a normal account that is free of charge.
* **The admin's area:** `admin.py` settings, `desk.py` customers,
  reports and forecast, `logs.py` app health. Providers, keys, plans, prices, GST and payment are changed there and work at
  once. What is saved there goes over the environment variables (`settings.py`, `WATCHDOG_<NAME>`). Keys are encrypted with
  `WATCHDOG_CONFIG_KEY`, which `deploy/azure/ownerapp.sh` makes and keeps; if it is lost, the keys must be typed again.
* **A new provider** is a class with `send()` in `channels.py`, a line in `build_channels()` and its fields in `admin.GROUPS`.
* **Test mode:** a way without a complete provider reaches nobody, and payment without Razorpay takes no money. App alarms
  (Web Push) are real and free. Tried only against stand-ins so far: Telegram, Exotel, Twilio, Meta WhatsApp, Message Central, Razorpay.
* **Telegram** (`telegram.py`, free): each person opens a personal link once; alerts come with photo and answer buttons.
* **Payment** (`payments.py`): one month at a time. After trial or month plus grace days, calls, SMS and WhatsApp stop.
  App alarms, Telegram and email never stop. A payment counts only after Razorpay itself confirms it.
* **What we see of a customer:** name, email, plan, numbers, site phones and their problems. Not: photos, mobile numbers, the
  people who are alerted. Every step we take is written down. Pausing a customer stops all their alerts.
* **Logs** hold kinds of errors and places in the code, scrubbed of addresses, numbers and keys; 30 days, phone statistics 90,
  at most 300 different entries a day. `GET /v1/summary` with the key from the admin's Settings gives reports and logs
  without names, read only.
* **The site phone is set up here** (`phones.py`, contract in the project's `site-api.md`, version 2): recorder, cameras, hours,
  tests, stop and start. The phone applies it and shows whether it has. A recorder's password is sealed in the owner's browser
  (RSA-OAEP) with a key that only that phone holds. The server passes it on and can't read it. Honest limit: the page comes
  from this server, so somebody who broke into it could change the page and read what is typed from then on.
* **Early warnings:** the phone reports charger, battery, heat, Wi-Fi, storage, cameras and permissions when they change. The
  owner hears once about a problem and once when it is solved. A dead phone is noticed after two missed reports: 11 to 21
  minutes with the ten-minute clock (`WATCHDOG_REPORT_SECONDS`).
* **Changes arrive** within seconds when the phone's wake-up line is open (ntfy.sh, free, no content, no guarantee;
  `WATCHDOG_WAKE_BASE=off` switches it off), otherwise at the next report.
* **Nobody is alerted without their yes.** Before the first email, call, SMS or WhatsApp to a person, we send them a code that
  the owner types. The owner's own confirmed addresses are exempt, and Telegram, where the person presses Start. A way that is
  connected later stays silent for a person until then, and the owner sees Confirm next to the name. Before SMS or WhatsApp
  go live: the approved code template must not say "never give this code to anyone" for this use.
* **Accounts:** anyone opens one with a code to their email, as soon as email is connected (admin's Settings, Your business:
  New customers; at most `WATCHDOG_SIGNUPS_PER_DAY`). An address that has an account already gets a note by email and the person
  who asks learns nothing. The admin can also invite: one link each, single use, for one email, seven days.
* **The site app** is given to signed-in owners only: a page that works for a day, for the site phone, leads to the download
  link from the admin's Settings. Whoever has the link behind it can pass it on, and the app contains the detection models.
* **Codes by email and mobile** (`codes.py`) are asked for opening an account, a new device, a forgotten password, changing
  password, email, mobile or authenticator, linking, replacing or unlinking a site phone, and deleting a site or the account.
  Not for daily use and not for answering alerts. Codes given once count for ten minutes on that device. A recovery code can
  stand in for one of the two, and is then replaced. A kind without a sender is in test mode and is not asked for.
  Without mobile codes, the free authenticator app takes their place once the owner has switched it on.
  Set up in the admin's Settings (or `deploy/azure/codes.sh`). Mobile senders (`WATCHDOG_PHONE_CODES`): `telegram` (free), `messagecentral` (says it needs no
  DLT registration of ours), `twilio-verify`, or `call`, `sms`, `whatsapp` for our own text, which for SMS in India needs
  a registered business, DLT and an approved template. All customers together: `WATCHDOG_PHONE_CODES_PER_DAY`.
* **Customers are kept apart** by storing each in a partition of their own, chosen from the session or phone key and never
  from the request. `test_every_address_refuses_another_customer` walks every route, also ones added later.
* **Not done yet:** a first code through each real sender, encrypting the
  authenticator keys with a key kept outside the database, and an outside security test.
* **One process only.** Locks are in memory, so never run two copies on one database.
* **A free server sleeps.** Phones report every ten minutes on the clock, so they wake it together. A job wakes it too, and during an alert the app keeps itself awake.
* **Camera off** takes effect on the server at once; the phone keeps watching, so that switching on again leaves no gap.
* Font: Anek Latin, SIL Open Font License (`web/anek-OFL.txt`). Demo photos: see `deploy/demo/media/ATTRIBUTION.txt`
  (tiger: にほ, CC BY 2.0, cropped; the others: Nkhotakota and SWG camera traps, CDLA-Permissive-1.0, cropped).
