#!/usr/bin/env bash
# The WatchDog owner app on Azure, next to what deploy.sh made, with always-free services only:
#   - Container Apps (sleeps when unused), in the existing environment
#   - its own container in the existing free-tier Cosmos DB database (it shares that throughput)
#   - a small job, every ten minutes, that wakes the app, so that it notices a site phone that went silent
# NEW_CODE=1 makes a new setup code: it opens a new admin account in place of a lost one. Customers and settings stay.
# Run it in Azure Cloud Shell. Running it again updates the app and keeps all data and the setup code.
set -euo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-predatoralert-rg}"
ENVIRONMENT="${ENVIRONMENT:-predatoralert-env}"
APP="${APP:-watchdog-app}"
JOB="${JOB:-watchdog-wake}"
IMAGE="${IMAGE:-ghcr.io/manojprasad1984/predatoralert:ownerapp}"
SITE_APP_URL="${SITE_APP_URL:-}"      # download link of the site phone app, shown to owners
SIGNUP_CODE="${SIGNUP_CODE:-}"        # opens the admin account, once; made up on the first run
[ -z "${NEW_CODE:-}" ] || SIGNUP_CODE="watchdog-$(head -c 9 /dev/urandom | od -An -tx1 | tr -d ' \n')"

say() { printf '\n== %s\n' "$*"; }
G=(-g "$RESOURCE_GROUP")

SUB="$(az account show --query id -o tsv)"
COSMOS_ACCOUNT="${COSMOS_ACCOUNT:-predatoralert-${SUB:0:6}}"
say "Database account $COSMOS_ACCOUNT"
FREE="$(az cosmosdb show -n "$COSMOS_ACCOUNT" "${G[@]}" --query enableFreeTier -o tsv)"
[ "$FREE" = true ] || { echo "This database account is not on the free tier. Stopped, so that nothing costs money."; exit 1; }
ENDPOINT="$(az cosmosdb show -n "$COSMOS_ACCOUNT" "${G[@]}" --query documentEndpoint -o tsv)"
KEY="$(az cosmosdb keys list -n "$COSMOS_ACCOUNT" "${G[@]}" --type keys --query primaryMasterKey -o tsv)"

random() { head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
EXISTS=false CONFIG_KEY=""
if az containerapp show -n "$APP" "${G[@]}" -o none 2>/dev/null; then
  EXISTS=true
  [ -n "$SIGNUP_CODE" ] || SIGNUP_CODE="$(az containerapp secret show -n "$APP" "${G[@]}" --secret-name signup-code --query value -o tsv)"
  # Locks the provider keys that are saved in the app. It must stay the same, or they have to be typed again.
  if [ -n "$(az containerapp secret list -n "$APP" "${G[@]}" --query "[?name=='config-key'].name" -o tsv)" ]; then
    CONFIG_KEY="$(az containerapp secret show -n "$APP" "${G[@]}" --secret-name config-key --query value -o tsv)"
  fi
fi
[ -n "$CONFIG_KEY" ] || CONFIG_KEY="$(random 32)"
[ -n "$SIGNUP_CODE" ] || SIGNUP_CODE="watchdog-$(random 9)"

SECRETS=("cosmos-key=$KEY" "signup-code=$SIGNUP_CODE" "config-key=$CONFIG_KEY")
ENVS=(WATCHDOG_STORE=cosmos "WATCHDOG_COSMOS_ENDPOINT=$ENDPOINT" WATCHDOG_COSMOS_KEY=secretref:cosmos-key WATCHDOG_SIGNUP_CODE=secretref:signup-code WATCHDOG_CONFIG_KEY=secretref:config-key)
ENVS+=(WATCHDOG_REPORT_SECONDS=600)
[ -z "$SITE_APP_URL" ] || ENVS+=("WATCHDOG_SITE_APP_URL=$SITE_APP_URL")

say "App $APP"
if $EXISTS; then
  az containerapp secret set -n "$APP" "${G[@]}" --secrets "${SECRETS[@]}" -o none
  # The new revision name makes Azure fetch the newest image.
  az containerapp update -n "$APP" "${G[@]}" --image "$IMAGE" --set-env-vars "${ENVS[@]}" --revision-suffix "r$(date +%m%d%H%M%S)" -o none
else
  az containerapp create -n "$APP" "${G[@]}" --environment "$ENVIRONMENT" --image "$IMAGE" --target-port 8080 --ingress external \
    --cpu 0.25 --memory 0.5Gi --min-replicas 0 --max-replicas 1 --secrets "${SECRETS[@]}" --env-vars "${ENVS[@]}" -o none
fi
URL="https://$(az containerapp show -n "$APP" "${G[@]}" --query properties.configuration.ingress.fqdn -o tsv)"

# Site phones report every ten minutes, all at the same time. That fits the free hours only if the app sleeps again after
# one minute instead of five. If Azure does not take that setting, they report every 30 minutes.
say "Sleep after one minute"
ID="$(az containerapp show -n "$APP" "${G[@]}" --query id -o tsv)"
API="https://management.azure.com$ID?api-version=2025-01-01"
az rest --method patch --url "$API" -o none --body "{\"properties\":{\"template\":{\"revisionSuffix\":\"s$(date +%m%d%H%M%S)\",\"scale\":{\"minReplicas\":0,\"maxReplicas\":1,\"cooldownPeriod\":60}}}}" || true
for _ in $(seq 24); do
  [ "$(az containerapp show -n "$APP" "${G[@]}" --query properties.provisioningState -o tsv)" = InProgress ] || break
  sleep 5
done
EVERY=600 CRON="*/10 * * * *"
if [ "$(az rest --method get --url "$API" --query properties.template.scale.cooldownPeriod -o tsv 2>/dev/null)" != 60 ]; then
  echo "Azure did not take it. Site phones report every 30 minutes instead."
  EVERY=1800 CRON="*/30 * * * *"
  az containerapp update -n "$APP" "${G[@]}" --set-env-vars "WATCHDOG_REPORT_SECONDS=$EVERY" --revision-suffix "t$(date +%m%d%H%M%S)" -o none
fi

say "Regular check for silent site phones"
if az containerapp job show -n "$JOB" "${G[@]}" -o none 2>/dev/null; then
  az containerapp job update -n "$JOB" "${G[@]}" --image "$IMAGE" --cron-expression "$CRON" -o none
else
  az containerapp job create -n "$JOB" "${G[@]}" --environment "$ENVIRONMENT" --image "$IMAGE" --trigger-type Schedule --cron-expression "$CRON" \
    --replica-timeout 240 --replica-retry-limit 1 --parallelism 1 --replica-completion-count 1 --cpu 0.25 --memory 0.5Gi \
    --env-vars "WATCHDOG_WAKE_URL=$URL" -o none
fi

say "Waiting for the app to answer"
curl -fsS --retry 12 --retry-delay 5 --retry-all-errors --max-time 60 "$URL/healthz" && echo
echo
echo "Owner app       : $URL"
echo "Admin page      : $URL/admin"
if curl -fsS --max-time 60 "$URL/api/config" | grep -q '"admin_setup":false'; then
  echo "Your admin account is set up already. Password and authenticator both lost? Run this again with NEW_CODE=1 in front."
else
  echo "Setup code      : $SIGNUP_CODE"
  echo "Open the admin page and set up your admin account with this code. It works once. Customers open the owner app and sign up themselves, once email is connected in Settings."
fi
echo "Email, Telegram, paid providers, plans and prices: open Settings on the admin page. No command is needed for them."
