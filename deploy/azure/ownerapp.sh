#!/usr/bin/env bash
# The WatchDog owner app on Azure, next to what deploy.sh made, with always-free services only:
#   - Container Apps (sleeps when unused), in the existing environment
#   - its own container in the existing free-tier Cosmos DB database (it shares that throughput)
#   - a small hourly job that wakes the app, so that it notices a site phone that went silent
# Run it in Azure Cloud Shell. Running it again updates the app and keeps all data and the setup code.
set -euo pipefail

RESOURCE_GROUP="${RESOURCE_GROUP:-predatoralert-rg}"
ENVIRONMENT="${ENVIRONMENT:-predatoralert-env}"
APP="${APP:-watchdog-app}"
JOB="${JOB:-watchdog-wake}"
IMAGE="${IMAGE:-ghcr.io/manojprasad1984/predatoralert:ownerapp}"
SITE_APP_URL="${SITE_APP_URL:-}"      # download link of the site phone app, shown to owners
SIGNUP_CODE="${SIGNUP_CODE:-}"        # opens our own first account, once; made up on the first run

say() { printf '\n== %s\n' "$*"; }
G=(-g "$RESOURCE_GROUP")

SUB="$(az account show --query id -o tsv)"
COSMOS_ACCOUNT="${COSMOS_ACCOUNT:-predatoralert-${SUB:0:6}}"
say "Database account $COSMOS_ACCOUNT"
FREE="$(az cosmosdb show -n "$COSMOS_ACCOUNT" "${G[@]}" --query enableFreeTier -o tsv)"
[ "$FREE" = true ] || { echo "This database account is not on the free tier. Stopped, so that nothing costs money."; exit 1; }
ENDPOINT="$(az cosmosdb show -n "$COSMOS_ACCOUNT" "${G[@]}" --query documentEndpoint -o tsv)"
KEY="$(az cosmosdb keys list -n "$COSMOS_ACCOUNT" "${G[@]}" --type keys --query primaryMasterKey -o tsv)"

EXISTS=false
if az containerapp show -n "$APP" "${G[@]}" -o none 2>/dev/null; then
  EXISTS=true
  [ -n "$SIGNUP_CODE" ] || SIGNUP_CODE="$(az containerapp secret show -n "$APP" "${G[@]}" --secret-name signup-code --query value -o tsv)"
fi
[ -n "$SIGNUP_CODE" ] || SIGNUP_CODE="watchdog-$(head -c 9 /dev/urandom | od -An -tx1 | tr -d ' \n')"

SECRETS=("cosmos-key=$KEY" "signup-code=$SIGNUP_CODE")
ENVS=(WATCHDOG_STORE=cosmos "WATCHDOG_COSMOS_ENDPOINT=$ENDPOINT" WATCHDOG_COSMOS_KEY=secretref:cosmos-key WATCHDOG_SIGNUP_CODE=secretref:signup-code)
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

say "Hourly check for silent site phones"
if ! az containerapp job show -n "$JOB" "${G[@]}" -o none 2>/dev/null; then
  az containerapp job create -n "$JOB" "${G[@]}" --environment "$ENVIRONMENT" --image "$IMAGE" --trigger-type Schedule --cron-expression "5 * * * *" \
    --replica-timeout 240 --replica-retry-limit 1 --parallelism 1 --replica-completion-count 1 --cpu 0.25 --memory 0.5Gi \
    --env-vars "WATCHDOG_WAKE_URL=$URL" -o none
fi

say "Waiting for the app to answer"
curl -fsS --retry 12 --retry-delay 5 --retry-all-errors --max-time 60 "$URL/healthz" && echo
echo
echo "Owner app       : $URL"
echo "Setup code      : $SIGNUP_CODE"
echo "Open your own account with the setup code first. It works once. Customers get a personal link: Settings, Invite a customer."
