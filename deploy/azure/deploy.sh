#!/usr/bin/env bash
# PredatorAlert on Azure using only always-free services (no 12-month offers needed):
#   - Azure Container Apps (Consumption, scale to zero): the demo and/or the central hub
#   - Azure Cosmos DB free tier (1000 RU/s, 25 GB): the hub's data, if HUB_STORE=cosmos
# Images come from GitHub Container Registry (free), built by .github/workflows/container.yml.
#
# Run it in Azure Cloud Shell (Bash, "No storage account required") or anywhere with the az CLI:
#   curl -fsSLO https://raw.githubusercontent.com/ManojPrasad1984/PrediatorAlert/main/deploy/azure/deploy.sh
#   bash deploy.sh
# Every setting below can be changed by setting it before the command, for example:
#   DEPLOY_HUB=false bash deploy.sh                      # demo only
#   HUB_STORE=sqlite DEPLOY_DEMO=false bash deploy.sh    # hub only, no Cosmos (data lost on restart)
# Running it again updates what is already there.
set -euo pipefail

# ---------------------------------------------------------------- settings
RESOURCE_GROUP="${RESOURCE_GROUP:-predatoralert-rg}"
LOCATION="${LOCATION:-centralindia}"
ENVIRONMENT="${ENVIRONMENT:-predatoralert-env}"
IMAGE="${IMAGE:-ghcr.io/manojprasad1984/predatoralert:latest}"
REGISTRY_USER="${REGISTRY_USER:-}"          # only if the GHCR image is private: GitHub user name
REGISTRY_TOKEN="${REGISTRY_TOKEN:-}"        # ...and a token with read:packages

DEPLOY_DEMO="${DEPLOY_DEMO:-true}"          # public demo for sales meetings
DEMO_APP="${DEMO_APP:-predatoralert-demo}"
DEMO_CPU="${DEMO_CPU:-0.25}"                # 0.25 vCPU + 0.5Gi used ~15% CPU and ~200 MB in tests
DEMO_MEMORY="${DEMO_MEMORY:-0.5Gi}"
DEMO_SYNC_TO_HUB="${DEMO_SYNC_TO_HUB:-true}" # demo also uploads its alerts to the hub (as site demo-1)

DEPLOY_HUB="${DEPLOY_HUB:-true}"            # central page for all resorts
HUB_APP="${HUB_APP:-predatoralert-hub}"
HUB_CPU="${HUB_CPU:-0.25}"
HUB_MEMORY="${HUB_MEMORY:-0.5Gi}"
HUB_STORE="${HUB_STORE:-cosmos}"            # cosmos (keeps data) or sqlite (lost on every restart)
HUB_SITES="${HUB_SITES:-demo-1}"            # space-separated site ids; a key is made for each new one
COSMOS_ACCOUNT="${COSMOS_ACCOUNT:-}"        # default: predatoralert-<first 6 of subscription id>

MIN_REPLICAS="${MIN_REPLICAS:-0}"           # 0 = sleeps when nobody uses it (stays inside the free grant)
MAX_REPLICAS="${MAX_REPLICAS:-1}"

# ---------------------------------------------------------------- helpers
say() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
ask_secret() {  # ask_secret VAR "prompt"  (keeps an existing environment value)
  local var="$1" prompt="$2"
  if [ -z "${!var:-}" ]; then read -r -s -p "$prompt: " "$var"; echo; fi
  [ -n "${!var}" ] || { echo "$var is required"; exit 1; }
}
newkey() { head -c 32 /dev/urandom | base64 | tr -d '/+=' | cut -c1-32; }
exists() { az containerapp show -n "$1" -g "$RESOURCE_GROUP" --query name -o tsv >/dev/null 2>&1; }
registry_args() {
  if [ -n "$REGISTRY_USER" ]; then
    echo --registry-server ghcr.io --registry-username "$REGISTRY_USER" --registry-password "$REGISTRY_TOKEN"
  fi
}

# deploy_app NAME PORT CPU MEMORY "secret=value ..." "ENV=value ..."
# (values must not contain spaces; generated keys never do)
deploy_app() {
  local name="$1" port="$2" cpu="$3" mem="$4" secrets="$5" envs="$6"
  # shellcheck disable=SC2046,SC2086
  if exists "$name"; then
    az containerapp secret set -n "$name" -g "$RESOURCE_GROUP" --secrets $secrets -o none
    az containerapp update -n "$name" -g "$RESOURCE_GROUP" --image "$IMAGE" --cpu "$cpu" --memory "$mem" \
      --min-replicas "$MIN_REPLICAS" --max-replicas "$MAX_REPLICAS" --set-env-vars $envs -o none
  else
    az containerapp create -n "$name" -g "$RESOURCE_GROUP" --environment "$ENVIRONMENT" --image "$IMAGE" \
      $(registry_args) --target-port "$port" --ingress external --cpu "$cpu" --memory "$mem" \
      --min-replicas "$MIN_REPLICAS" --max-replicas "$MAX_REPLICAS" \
      --secrets $secrets --env-vars $envs -o none
  fi
  az containerapp show -n "$name" -g "$RESOURCE_GROUP" --query properties.configuration.ingress.fqdn -o tsv
}

# ---------------------------------------------------------------- start
az account show --query "{subscription:name, id:id}" -o table
SUB_SHORT="$(az account show --query id -o tsv | cut -c1-6)"
COSMOS_ACCOUNT="${COSMOS_ACCOUNT:-predatoralert-$SUB_SHORT}"

say "Registering resource providers (first time takes a minute)"
az provider register -n Microsoft.App --wait
[ "$DEPLOY_HUB" = true ] && [ "$HUB_STORE" = cosmos ] && az provider register -n Microsoft.DocumentDB --wait

say "Resource group $RESOURCE_GROUP in $LOCATION"
az group create -n "$RESOURCE_GROUP" -l "$LOCATION" -o none

say "Container Apps environment (no Log Analytics: that is billed)"
if ! az containerapp env show -n "$ENVIRONMENT" -g "$RESOURCE_GROUP" -o none 2>/dev/null; then
  az containerapp env create -n "$ENVIRONMENT" -g "$RESOURCE_GROUP" -l "$LOCATION" --logs-destination none -o none
fi

HUB_URL=""
DEMO_KEY=""
if [ "$DEPLOY_HUB" = true ]; then
  COSMOS_ENV=""
  COSMOS_SECRET=""
  if [ "$HUB_STORE" = cosmos ]; then
    say "Cosmos DB free tier account $COSMOS_ACCOUNT (one free account per subscription)"
    if ! az cosmosdb show -n "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" -o none 2>/dev/null; then
      az cosmosdb create -n "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" --enable-free-tier true \
        --default-consistency-level Session \
        --locations regionName="$LOCATION" failoverPriority=0 isZoneRedundant=False -o none \
        || { echo "Cosmos create failed. If the free tier is already used in this subscription, re-run with HUB_STORE=sqlite or COSMOS_ACCOUNT=<that account>."; exit 1; }
    fi
    az cosmosdb sql database show -a "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" -n predatoralert -o none 2>/dev/null \
      || az cosmosdb sql database create -a "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" -n predatoralert --throughput 400 -o none
    az cosmosdb sql container show -a "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" -d predatoralert -n items -o none 2>/dev/null \
      || az cosmosdb sql container create -a "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" -d predatoralert -n items \
           --partition-key-path /site_id -o none
    COSMOS_ENDPOINT="$(az cosmosdb show -n "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" --query documentEndpoint -o tsv)"
    COSMOS_KEY="$(az cosmosdb keys list -n "$COSMOS_ACCOUNT" -g "$RESOURCE_GROUP" --type keys --query primaryMasterKey -o tsv)"
    COSMOS_SECRET="cosmos-key=$COSMOS_KEY"
    COSMOS_ENV="COSMOS_ENDPOINT=$COSMOS_ENDPOINT COSMOS_KEY=secretref:cosmos-key"
  fi

  say "Hub site keys"
  # Keep keys that already exist on the hub, add a new key for each new site.
  OLD_KEYS=""
  if exists "$HUB_APP"; then
    OLD_KEYS="$(az containerapp secret show -n "$HUB_APP" -g "$RESOURCE_GROUP" --secret-name site-keys --query value -o tsv 2>/dev/null || true)"
  fi
  HUB_KEYS="$OLD_KEYS"
  for site in $HUB_SITES; do
    case ",$HUB_KEYS," in *",$site:"*) ;; *) HUB_KEYS="${HUB_KEYS:+$HUB_KEYS,}$site:$(newkey)";; esac
  done
  ask_secret HUB_PASSWORD "Choose a password for the hub page (user admin, no spaces)"

  say "Hub app $HUB_APP (store: $HUB_STORE)"
  HUB_FQDN="$(deploy_app "$HUB_APP" 8780 "$HUB_CPU" "$HUB_MEMORY" \
    "site-keys=$HUB_KEYS hub-password=$HUB_PASSWORD $COSMOS_SECRET" \
    "PREDATORALERT_MODE=hub PREDATORALERT_HUB_KEYS=secretref:site-keys PREDATORALERT_HUB_PASSWORD=secretref:hub-password PREDATORALERT_HUB_STORE=$HUB_STORE $COSMOS_ENV PORT=8780")"
  HUB_URL="https://$HUB_FQDN"
  DEMO_KEY="$(tr ',' '\n' <<<"$HUB_KEYS" | sed -n 's/^demo-1://p')"
fi

if [ "$DEPLOY_DEMO" = true ]; then
  ask_secret DEMO_PASSWORD "Choose a password for the demo dashboard (user admin, no spaces)"
  TELEGRAM_TOKEN="${TELEGRAM_TOKEN:-}"
  TELEGRAM_CHAT_IDS="${TELEGRAM_CHAT_IDS:-}"
  TG_ON=false; [ -n "$TELEGRAM_TOKEN" ] && [ -n "$TELEGRAM_CHAT_IDS" ] && TG_ON=true
  SYNC_ON=false; [ "$DEMO_SYNC_TO_HUB" = true ] && [ -n "$HUB_URL" ] && [ -n "$DEMO_KEY" ] && SYNC_ON=true

  say "Demo app $DEMO_APP (Telegram: $TG_ON, uploads to hub: $SYNC_ON)"
  DEMO_FQDN="$(deploy_app "$DEMO_APP" 8765 "$DEMO_CPU" "$DEMO_MEMORY" \
    "dashboard-password=$DEMO_PASSWORD telegram-token=${TELEGRAM_TOKEN:-none} cloud-key=${DEMO_KEY:-none}" \
    "PREDATORALERT_DASHBOARD_PASSWORD=secretref:dashboard-password PREDATORALERT_TELEGRAM_ENABLED=$TG_ON PREDATORALERT_TELEGRAM_TOKEN=secretref:telegram-token PREDATORALERT_TELEGRAM_CHAT_IDS=${TELEGRAM_CHAT_IDS:-none} PREDATORALERT_CLOUD_ENABLED=$SYNC_ON PREDATORALERT_CLOUD_URL=${HUB_URL:-none} PREDATORALERT_CLOUD_SITE=demo-1 PREDATORALERT_CLOUD_KEY=secretref:cloud-key")"
fi

say "Done"
[ "$DEPLOY_DEMO" = true ] && echo "Demo dashboard : https://$DEMO_FQDN   (user admin)"
if [ "$DEPLOY_HUB" = true ]; then
  echo "Hub page       : $HUB_URL   (user admin)"
  echo
  echo "Site keys (put one in each resort's config.yaml under cloud:, keep them private):"
  tr ',' '\n' <<<"$HUB_KEYS" | sed 's/^/  /'
fi
echo
echo "Both apps sleep when unused; the first page load after a pause takes a few seconds."
echo "Remove everything: az group delete -n $RESOURCE_GROUP"
