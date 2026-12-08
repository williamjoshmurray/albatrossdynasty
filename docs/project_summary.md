# Dynasty Analytics: project summary

Dynasty Analytics is a private-beta research app for comparing fantasy production, market perception, and rookie-pick outcomes in dynasty football leagues.

## Current experience

A user signs in with Microsoft Entra, enters a Sleeper username, selects a league, and gets a league-specific comparison dashboard. The browser reports background build progress and opens the dashboard when the build completes.

The dashboard currently provides:

- League-scored NFL player production across seasons and production windows.
- Points above replacement and points versus the median dedicated starter.
- A market rank versus production percentile scatterplot, with player-position filters and a visual median crosshair.
- Draft-origin labels from Sleeper startup and rookie histories.
- Historical rookie-pick production summaries and FantasyCalc market value summaries.

## How to read the measures

Points above replacement estimates how many fantasy points a player added over the league-specific replacement baseline. Points versus median starter compares a player's production with a typical player in a dedicated starting slot at that position. The market chart compares within-position market and production percentiles. These are production and market measures, not wins; a future wins-above-replacement model would need matchup score distributions and a point-to-win conversion.

Rookie-pick outcomes group historical players by the slot where they were drafted. The result depends on league draft histories and sample size. FantasyCalc values are kept separate from NFL production and are shown as a distinct market aggregation.

## Captured beta screens

The following screenshots were selected from the first Azure beta session. They show the setup flow, league selection, a completed comparison view, and the rookie-pick market/outcome visual.

### Sleeper setup

![Sleeper username and season setup](screenshots/01-sleeper-setup.jpg)

### League selection

![Sleeper league selection](screenshots/02-sleeper-league-selection.jpg)

### Dashboard build progress

![Dashboard build progress](screenshots/03-dashboard-building.jpg)

### Player market and production comparison

![Player market and production comparison](screenshots/04-player-market-comparison.jpg)

### Rookie-pick market value distribution

![Rookie-pick market value distribution](screenshots/05-rookie-pick-market-values.jpg)

### Rookie-pick historical outcome detail

![Rookie-pick outcome detail](screenshots/06-rookie-outcomes-detail.jpg)

## Project status

- Local Python analytics pipeline: available.
- Azure private beta: deployed to a Linux Python App Service with Microsoft sign-in and per-account dashboard storage.
- Data refresh: in-process scheduled refresh for FantasyCalc market values, current-season nflverse stats, and Sleeper draft history.
- Future modeling work: matchup-level wins above replacement, uncertainty intervals, and broader position/scoring coverage.
