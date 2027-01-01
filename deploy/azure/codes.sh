#!/usr/bin/env bash
# Connects the senders of the security codes to the owner app. Run it in Azure Cloud Shell, after ownerapp.sh.
# It asks for each key and hides what is typed. The keys go into the app's secrets on Azure and nowhere else.
# Not needed if you type the keys in the app instead (admin page, Settings): what is saved there goes first.
# Leave an answer empty to keep what is there. Run it again any time.
set -euo pipefail
G=(-n "${APP:-watchdog-app}" -g "${RESOURCE_GROUP:-predatoralert-rg}")
ask() { printf '%s: ' "$1" >/dev/tty; IFS= read -r "$2" </dev/tty; }
hide() { printf '%s (not shown while you type): ' "$1" >/dev/tty; IFS= read -rs "$2" </dev/tty; echo >/dev/tty; }

az containerapp show "${G[@]}" -o none || { echo "The owner app is not on Azure yet. Run ownerapp.sh first."; exit 1; }
SECRETS=() ENVS=()

echo "1. Email codes, through a Gmail address made for this business"
ask "Gmail address" MAIL
if [ -n "$MAIL" ]; then
  hide "Its 16-letter app password" PASS
  PASS="${PASS// /}"
  [ "${#PASS}" = 16 ] || { echo "An app password has 16 letters. Nothing was changed."; exit 1; }
  SECRETS+=("smtp-password=$PASS")
  ENVS+=(WATCHDOG_SMTP_HOST=smtp.gmail.com WATCHDOG_SMTP_PORT=587 "WATCHDOG_SMTP_USER=$MAIL" "WATCHDOG_SMTP_FROM=$MAIL" WATCHDOG_SMTP_PASSWORD=secretref:smtp-password)
fi

echo "2. Mobile codes, through Message Central (VerifyNow)"
ask "Customer ID" CUSTOMER
if [ -n "$CUSTOMER" ]; then
  hide "Message Central password" PASS
  [ -n "$PASS" ] || { echo "The password is empty. Nothing was changed."; exit 1; }
  SECRETS+=("messagecentral-password=$PASS")
  ENVS+=(WATCHDOG_PHONE_CODES=messagecentral "WATCHDOG_MESSAGECENTRAL_CUSTOMER=$CUSTOMER" WATCHDOG_MESSAGECENTRAL_PASSWORD=secretref:messagecentral-password)
fi
[ "${#ENVS[@]}" -gt 0 ] || { echo "Nothing to change."; exit 0; }

API="https://management.azure.com$(az containerapp show "${G[@]}" --query id -o tsv)?api-version=2025-01-01"
sleeps() { az rest --method get --url "$API" --query properties.template.scale.cooldownPeriod -o tsv 2>/dev/null || true; }
BEFORE="$(sleeps)"
az containerapp secret set "${G[@]}" --secrets "${SECRETS[@]}" -o none
az containerapp update "${G[@]}" --set-env-vars "${ENVS[@]}" --revision-suffix "r$(date +%m%d%H%M%S)" -o none
# Older command line versions forget how soon the app sleeps, which would use up the free hours.
if [ "$BEFORE" = 60 ] && [ "$(sleeps)" != 60 ]; then
  az rest --method patch --url "$API" -o none --body "{\"properties\":{\"template\":{\"revisionSuffix\":\"s$(date +%m%d%H%M%S)\",\"scale\":{\"minReplicas\":0,\"maxReplicas\":1,\"cooldownPeriod\":60}}}}"
  sleep 20
fi
URL="https://$(az containerapp show "${G[@]}" --query properties.configuration.ingress.fqdn -o tsv)"
echo
echo "Done. Codes are on (true = connected):"
curl -fsS --retry 12 --retry-delay 5 --retry-all-errors --max-time 60 "$URL/api/config" | grep -o '"codes":{[^}]*}'
echo "Now open $URL, go to Settings and confirm your email and your mobile."
