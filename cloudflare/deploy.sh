#!/usr/bin/env bash
# Deploys the Worker of opendata.unytics.io/mcp (worker.js) with the address of the Cloud Run service it forwards to.
#
#   PROJECT_ID=... REGION=... CLOUDFLARE_API_TOKEN=... CLOUDFLARE_ACCOUNT_ID=... cloudflare/deploy.sh
#
# The address of the service holds the project number: it is read here and given to wrangler, never printed.
set -euo pipefail
cd "$(dirname "$0")"
SERVICE=${SERVICE:-opendata-mcp}

missing=()
for name in PROJECT_ID REGION CLOUDFLARE_API_TOKEN CLOUDFLARE_ACCOUNT_ID; do
  [ -n "${!name:-}" ] || missing+=("$name")
done
if [ ${#missing[@]} -gt 0 ]; then
  echo "::error::Cannot deploy the Worker: missing ${missing[*]} (see README.md, Maintainers)"
  exit 1
fi

url=$(gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" --format 'value(status.url)' 2>/dev/null || true)
if [ -z "$url" ]; then
  echo "::error::No Cloud Run service $SERVICE yet: run the workflow deploy-mcp first"
  exit 1
fi
echo "::add-mask::$url"
npx --yes wrangler@4 deploy --var "MCP_ORIGIN:$url"
