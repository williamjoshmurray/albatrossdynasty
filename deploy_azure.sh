#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="${AZURE_WEBAPP_NAME:?Set AZURE_WEBAPP_NAME to your existing App Service name.}"
RESOURCE_GROUP="${AZURE_RESOURCE_GROUP:?Set AZURE_RESOURCE_GROUP to your resource group.}"
SUBSCRIPTION_ID="${AZURE_SUBSCRIPTION_ID:-}"
TENANT_ID="${AZURE_TENANT_ID:-}"
BUILD_DIR="$(mktemp -d "${TMPDIR:-/tmp}/dynasty-analytics-app.XXXXXX")"
BUNDLE="$BUILD_DIR/app.zip"
trap 'rm -rf "$BUILD_DIR"' EXIT

if ! command -v az >/dev/null 2>&1; then
  echo "Azure CLI is required. Install it from https://learn.microsoft.com/cli/azure/install-azure-cli." >&2
  exit 1
fi

if ! az account show >/dev/null 2>&1; then
  if [[ -n "$TENANT_ID" ]]; then
    az login --tenant "$TENANT_ID" --output none
  else
    az login --output none
  fi
fi
if [[ -n "$SUBSCRIPTION_ID" ]]; then
  az account set --subscription "$SUBSCRIPTION_ID"
fi

python3 - "$ROOT" "$BUNDLE" <<'PY'
from pathlib import Path
from sys import argv
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(argv[1])
bundle = Path(argv[2])
paths = [
    root / "web_app.py",
    root / "requirements.txt",
    root / "startup.sh",
    root / "web" / "index.html",
]
paths.extend(sorted((root / "dynasty_analytics").glob("*.py")))
with ZipFile(bundle, "w", ZIP_DEFLATED) as archive:
    for path in paths:
        if not path.is_file():
            raise SystemExit(f"Required deployment file is missing: {path.relative_to(root)}")
        archive.write(path, path.relative_to(root))
PY

echo "Deploying $APP_NAME in $RESOURCE_GROUP..."
az webapp deploy \
  --resource-group "$RESOURCE_GROUP" \
  --name "$APP_NAME" \
  --src-path "$BUNDLE" \
  --type zip \
  --track-status false

echo "Current App Service state:"
az webapp show \
  --resource-group "$RESOURCE_GROUP" \
  --name "$APP_NAME" \
  --query '{state:state,host:defaultHostName}' \
  --output json
echo "Open: https://$(az webapp show --resource-group "$RESOURCE_GROUP" --name "$APP_NAME" --query defaultHostName --output tsv)/"
