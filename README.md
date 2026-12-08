# Dynasty Analytics

A local-first dynasty fantasy football research app that compares league-scored NFL production with dynasty market consensus and historical rookie-pick outcomes.

The project currently has two ways to use the analysis:

- **Local analytics:** a Python CLI builds a standalone interactive dashboard from Sleeper, nflverse, and FantasyCalc data.
- **Private beta web app:** an Azure App Service signs in invited users, asks for a Sleeper username, and builds a dashboard for a selected league.

See the [project summary and screenshots](docs/project_summary.md) and the [Azure beta notes](docs/azure_private_beta.md).

## What it shows

- Weekly and seasonal fantasy points above a league-specific replacement baseline.
- Points versus the median player at a dedicated starting slot for that position.
- A market-rank versus production-percentile chart with position filters, crosshairs, and player hover labels.
- Original startup or rookie draft position for players when league history is available; otherwise `FA` when a player was not found in draft history.
- Historical rookie-pick outcomes summarized over different production windows, with FantasyCalc player-market values as a separate view.

Market value and production are deliberately separate signals. The current production measures are **fantasy points**, not wins or win probability. A true wins-above-replacement estimate would need matchup-level scoring distributions and a model that converts point differences into expected wins.

## Run the local analytics workflow

Requirements: Python 3.10+ and network access to the data sources. Sleeper is read-only and does not require an API token. On macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Discover leagues for a Sleeper username and season:

```bash
python -m dynasty_analytics.cli leagues --username YOUR_SLEEPER_USERNAME --season 2026
```

Download league snapshots, player IDs, draft history, and weekly NFL stats, then build the dashboard:

```bash
python -m dynasty_analytics.cli sync-user --username YOUR_SLEEPER_USERNAME --season 2026
python -m dynasty_analytics.cli sync-players
python -m dynasty_analytics.cli sync-acquisitions
python -m dynasty_analytics.cli sync-nflverse --start-season 2016 --end-season 2026
python -m dynasty_analytics.cli build-surplus --start-season 2016 --end-season 2026
python -m dynasty_analytics.cli sync-fantasycalc
python -m dynasty_analytics.cli build-comparison
```

Replace `2026` with the season you want to analyze. Current-season data can change during the NFL season. To update the cached current season before rebuilding:

```bash
python -m dynasty_analytics.cli sync-nflverse --start-season 2026 --end-season 2026 --refresh
python -m dynasty_analytics.cli build-surplus --start-season 2016 --end-season 2026
python -m dynasty_analytics.cli build-comparison
```

The standalone dashboard is written to `outputs/player-market-comparison.html`. Open that file in a browser (for example, `open outputs/player-market-comparison.html` on macOS). The first nflverse download can take a while; later runs reuse local caches. Raw data, derived CSVs, and generated dashboards are excluded from Git because league snapshots can contain roster and manager information.

The hosted web flow relies on Azure App Service Authentication headers. For local use, the supported path is the CLI-generated dashboard; the hosted authentication flow is documented separately.

## Metrics and limitations

- **Points above replacement:** player fantasy points less a position and week replacement baseline. League lineup slots, including FLEX and SUPER_FLEX, inform the baseline.
- **Points vs. median starter:** a season or selected-window comparison to the median full-season total among the top N players at the position, where N is the league's number of dedicated starting slots at that position. FLEX and SUPER_FLEX do not increase this benchmark.
- **FantasyCalc market values:** a community market signal, shown as values/ranks and not treated as fantasy points.
- **Rookie-pick outcomes:** historical player production and current market values for players selected at the same draft slot. Small cohort sizes and missing draft histories affect the summaries.

Current scoring supports QB/RB/WR/TE. Kicker, defense, and some uncommon scoring bonuses are not yet represented. See [data sources and use constraints](docs/data_sources.md) for source attribution, caching, and terms notes.

## Deploy the private beta

The Azure App Service must already exist and be configured for Entra sign-in, persistent storage, beta-user allowlisting, and the startup command. `deploy_azure.sh` packages only application code and deploys it to an existing App Service. Configure the required `AZURE_RESOURCE_GROUP` and `AZURE_WEBAPP_NAME` variables first; details and the current beta resource layout are in [the Azure notes](docs/azure_private_beta.md).

Do not commit Entra secrets, local API credentials, raw league snapshots, generated dashboards, or Azure deployment archives.

No software license has been selected yet. Choose one before publishing a public repository; without a license, others do not receive permission to reuse the code.

## Repository layout

- `dynasty_analytics/` — Sleeper, nflverse, FantasyCalc, production valuation, and dashboard pipeline.
- `web_app.py` and `web/` — private-beta Flask app and setup flow.
- `deploy_azure.sh` and `startup.sh` — source-only App Service deployment and Gunicorn startup.
- `docs/` — project overview, screenshots, data-source notes, and Azure configuration.
