# Azure private beta

## Current deployment

The private beta is running on an Azure App Service for Linux with Python 3.12 in the West US 3 region. It uses a Basic B1 plan, one instance, and Always On. The web app is gated by App Service Authentication with Microsoft Entra sign-in and an application-level beta email allowlist.

- **Resource group:** `AlbatrossDynasty`
- **App Service:** `albatross-dynasty-beta`
- **Subscription:** `Murr` (`56457a22-26f7-43a1-88af-e145f0de0d01`)
- **Tenant:** `053dcd96-a87a-4814-b08d-ef12b97fcbcd`
- **Beta URL:** [Dynasty Analytics](https://albatross-dynasty-beta-c9dmahfchhaffpg8.westus3-01.azurewebsites.net/)

The app registration uses the basic `User.Read` profile permission for sign-in. The App Service identity provider handles the credential; secrets belong in Azure configuration or Key Vault, never in this repository.

## App Service configuration

The current site uses these settings and conventions:

| Setting | Current value or purpose |
| --- | --- |
| `DYNASTY_STORAGE_ROOT` | `/home/data`, for persistent app files |
| `WEBSITES_ENABLE_APP_SERVICE_STORAGE` | `true` |
| `BETA_ALLOWED_EMAILS` | Comma-separated invited account emails; currently restricted to the owner |
| `BETA_ALLOWED_TENANT_ID` | The Entra tenant allowed to sign in |
| `SCM_DO_BUILD_DURING_DEPLOYMENT` | `true`, to let Oryx install Python dependencies |
| Startup command | `bash startup.sh` |
| App Service Authentication | Microsoft Entra provider, authentication required, `User.Read` |

The deployment bundle includes source and dependency manifests only. Sleeper snapshots, market caches, processed data, and generated dashboards are written to persistent storage and are not part of the ZIP deployment.

## Refresh jobs and runtime shape

The Flask app starts a small APScheduler background scheduler and a one-worker thread pool for league builds. The current refresh cadence is:

- FantasyCalc market values every three hours.
- Current-season nflverse production daily at 12:30 UTC.
- Sleeper draft history Sundays at 13:00 UTC.

The current design assumes one App Service instance. Scaling out would create multiple schedulers and in-process job workers; move those jobs to Azure Functions or another single-consumer queue before scaling horizontally.

## Deploy an update

Requirements: Azure CLI installed, access to the target subscription, and an existing configured App Service. Set environment variables in the terminal; no secrets are needed by the script:

```bash
export AZURE_RESOURCE_GROUP="AlbatrossDynasty"
export AZURE_WEBAPP_NAME="albatross-dynasty-beta"
export AZURE_SUBSCRIPTION_ID="56457a22-26f7-43a1-88af-e145f0de0d01"
export AZURE_TENANT_ID="053dcd96-a87a-4814-b08d-ef12b97fcbcd"
./deploy_azure.sh
```

If Azure CLI is not already signed in, the script runs `az login` (using `AZURE_TENANT_ID` when set). It then builds a temporary ZIP containing only the app entry point, Python package, requirements, startup command, and web setup page; publishes that package with `az webapp deploy`; and reports the App Service state. It does not create the resource group or App Service, configure Entra authentication, or change App Service settings.

To deploy to a different Azure app, supply that app's resource group, App Service name, subscription ID, and tenant ID. Configure Entra sign-in, app settings, storage, and the allowlist for that environment first.

## Operations and costs

The app plan incurs charges while it exists, including when nobody is using the site. Check current Azure pricing for the region and subscription before changing the tier. Keep track of the Entra app credential's configured expiration and rotate it before it expires. Add beta users by updating `BETA_ALLOWED_EMAILS` in App Service configuration; do not add the allowlist to source control.

For current status, view App Service **Overview**, **Configuration**, **Authentication**, **Log stream**, and **Deployment Center** in the Azure portal. The deployment script also checks whether the App Service reports `Running` after publishing.
