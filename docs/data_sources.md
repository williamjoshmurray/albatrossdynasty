# Data sources and use constraints

## Sleeper

- **Use:** league settings and scoring, rosters, manager metadata, draft history, traded picks, and player ID mapping.
- **Access:** public read-only API; no token required.
- **Terms:** Sleeper documents free non-commercial API use and asks commercial users to contact them about licensing.
- **Refresh:** league snapshots on demand; player ID map no more than once per day; draft histories cached and refreshed on schedule or manually.
- **Attribution:** [Sleeper API documentation](https://docs.sleeper.com/).

## nflverse

- **Use:** weekly NFL player stats, rescored against the selected Sleeper league's scoring settings.
- **Access:** compressed CSV files from the [nflverse player stats release](https://github.com/nflverse/nflverse-data/releases/tag/stats_player).
- **License:** nflverse states that most release data, including player stats, is CC BY 4.0. Attribute nflverse and any named upstream providers when redistributing or incorporating the data.
- **Refresh:** historical seasons are cached locally; `--refresh` redownloads existing seasons. Current-season files update during the NFL season.
- **Attribution:** [nflverse data repository](https://github.com/nflverse/nflverse-data) and [nflverse licensing notes](https://github.com/nflverse).

## FantasyCalc

- **Use:** crowd/trade-derived player and rookie-pick market values. Market value is a separate signal from modeled NFL production.
- **Access:** documented `GET /values/current` endpoint supports dynasty, QB format, team count, PPR, and TE-premium tiers. Responses use Sleeper IDs where available and mark rookie picks as `PICK`.
- **Terms:** review [FantasyCalc terms of usage](https://fantasycalc.com/terms-of-usage) before redistribution or broader use. The API documentation describes monthly active user thresholds and restrictions on recreating FantasyCalc features.
- **Refresh/cache:** cache each supported league format and reuse it; refresh no more often than once every three hours.
- **Attribution:** every page displaying FantasyCalc data or derivatives must visibly link to FantasyCalc. The hosted dashboard includes this attribution.
- **Format mapping:** the current TE-premium mapping to FantasyCalc's preset tiers is approximate.
- **References:** [FantasyCalc API docs](https://fantasycalc.com/api-docs) and [Terms of Usage](https://fantasycalc.com/terms-of-usage).

## KeepTradeCut

There is no automated integration. KTC has stated that it does not provide an API or CSV export and prohibits scraping its player values or using the full value set in tools/resources. FantasyCalc is the market source used by this project.

- **Reference:** [KTC FAQ](https://keeptradecut.com/frequently-asked-questions?open=fantasy-overview).

## General

The local prototype is for personal analysis and the hosted app is a private beta. Before redistributing data or launching a public/commercial service, recheck each provider's current terms and confirm that API use, caching, and retained data are covered.
