"""Build a local market-versus-production comparison dashboard."""

import csv
import json
import math
import os
import statistics
from collections import defaultdict
from pathlib import Path

from .nflverse import load_league_snapshots
from .rookie_outcomes import build_rookie_pick_outcomes


SEASON_FILE = Path("data/processed/player_season_surplus.csv")
MARKET_FILE = Path("data/processed/fantasycalc_market_values.csv")
RAW_DIR = Path(os.environ.get("DYNASTY_DATA_DIR", "data/raw"))
OUTPUT_FILE = Path("outputs/player-market-comparison.html")


class ComparisonDataError(RuntimeError):
    """Raised when the local inputs needed for a comparison are unavailable."""


def _read_csv(path):
    with path.open("r", newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def _number(value):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _percentiles(records, field, group_field):
    groups = defaultdict(list)
    for row in records:
        value = row.get(field)
        if value is not None:
            groups[tuple(row.get(name, "") for name in group_field)].append(row)
    for group in groups.values():
        ordered = sorted(group, key=lambda item: (-item[field], item.get("name", "")))
        count = len(ordered)
        for rank, row in enumerate(ordered, 1):
            row[field + "_rank"] = rank
            row[field + "_percentile"] = round(100 * (count - rank) / max(count - 1, 1), 1)


def _load_seasons(path):
    if not path.exists():
        raise ComparisonDataError("Missing season surplus file: {}. Run build-surplus first.".format(path))
    rows = _read_csv(path)
    if not rows:
        raise ComparisonDataError("Season surplus file is empty: {}".format(path))
    available = sorted({int(row["season"]) for row in rows})
    if not available:
        raise ComparisonDataError("No seasons found in {}".format(path))
    latest_complete = max(available)
    weeks_by_season = defaultdict(set)
    # Exclude the newest season when the project has only partial weekly data for it.
    # The weekly file tells us how far into each season the current refresh has reached.
    week_file = path.with_name("player_week_surplus.csv")
    if week_file.exists():
        week_rows = _read_csv(week_file)
        for row in week_rows:
            weeks_by_season[int(row["season"])].add(int(row["week"]))
        complete = [year for year, weeks in weeks_by_season.items() if len(weeks) >= 17]
        if complete:
            latest_complete = max(complete)
    latest_available = max(available)
    latest_week = max(weeks_by_season.get(latest_available, {0}))
    return rows, latest_complete, latest_available, latest_week


def _load_rosters(raw_path):
    roster_ids = defaultdict(set)
    leagues = {}
    league_teams = {}
    for snapshot in load_league_snapshots(raw_path):
        league = snapshot.get("league") or {}
        league_id = str(league.get("league_id", ""))
        leagues[league_id] = league.get("name", league_id)
        league_teams[league_id] = int(league.get("total_rosters") or 0)
        for roster in snapshot.get("rosters") or []:
            player_ids = (roster.get("players") or []) + (roster.get("reserve") or []) + (roster.get("taxi") or [])
            roster_ids[league_id].update(str(player_id) for player_id in player_ids if player_id)
    players_path = Path(raw_path) / "sleeper_players_nfl.json"
    player_map = {}
    if players_path.exists():
        with players_path.open("r", encoding="utf-8") as source:
            player_map = json.load(source)
    return roster_ids, leagues, player_map, league_teams


def _load_acquisition_labels(raw_path, league_ids):
    labels = {}
    complete_by_league = {}
    for league_id in league_ids:
        path = Path(raw_path) / "sleeper_acquisitions_{}.json".format(league_id)
        if not path.exists():
            complete_by_league[league_id] = False
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        complete_by_league[league_id] = bool(payload.get("history_complete"))
        drafts = [
            entry
            for historical_league in payload.get("leagues", [])
            for entry in historical_league.get("drafts", [])
        ]
        drafts.sort(key=lambda entry: (
            int(entry["draft"].get("season") or 0),
            int(entry["draft"].get("start_time") or entry["draft"].get("created") or 0),
        ))
        for entry in drafts:
            draft = entry["draft"]
            kind = entry.get("draft_kind") or "rookie"
            season = str(draft.get("season", ""))
            teams = int((draft.get("settings") or {}).get("teams") or 0)
            for pick in entry.get("picks", []):
                player_id = str(pick.get("player_id") or "")
                if not player_id:
                    continue
                try:
                    round_number = int(pick.get("round") or 0)
                    overall = int(pick.get("pick_no") or 0)
                    within_round = (
                        overall - (round_number - 1) * teams
                        if overall and teams else int(pick.get("draft_slot") or 0)
                    )
                    if not round_number or not within_round:
                        continue
                except (TypeError, ValueError):
                    continue
                slot = "{}.{}".format(round_number, str(within_round).zfill(2))
                label = "Startup {}".format(slot) if kind == "startup" else "Rookie {} · {}".format(season, slot)
                labels.setdefault((league_id, player_id), label)
    return labels, complete_by_league


def build_comparison_data(season_path=SEASON_FILE, market_path=MARKET_FILE, raw_path=RAW_DIR):
    season_rows, latest_complete, current_season, current_week = _load_seasons(Path(season_path))
    roster_ids, roster_leagues, player_map, league_teams = _load_rosters(Path(raw_path))
    acquisition_labels, acquisition_complete = _load_acquisition_labels(raw_path, roster_leagues)
    first_season = latest_complete - 2
    target_seasons = {str(year) for year in range(first_season, latest_complete + 1)}
    starter_counts_by_season = defaultdict(dict)
    baseline_path = Path(season_path).with_name("replacement_baselines.csv")
    if baseline_path.exists():
        for row in _read_csv(baseline_path):
            season = str(row["season"])
            if season in target_seasons or season in {str(latest_complete), str(current_season)}:
                key = (row["league_id"], row["position"], season)
                starter_counts_by_season[key][row["week"]] = int(
                    row.get("dedicated_positional_starters") or row["positional_starters"]
                )
    starter_counts = {}
    league_positions = {(league, position) for league, position, _ in starter_counts_by_season}
    for league_id, position in league_positions:
        latest_counts = list(starter_counts_by_season.get((league_id, position, str(latest_complete)), {}).values())
        current_counts = list(starter_counts_by_season.get((league_id, position, str(current_season)), {}).values())
        period_counts = [
            count
            for season in target_seasons
            for count in starter_counts_by_season.get((league_id, position, season), {}).values()
        ]
        starter_counts[(league_id, position)] = {
            "latest": statistics.median(latest_counts) if latest_counts else None,
            "current": statistics.median(current_counts) if current_counts else None,
            "3yr": statistics.median(period_counts) if period_counts else None,
        }
    totals = {}
    all_leagues = {}
    all_leagues.update(roster_leagues)
    for row in season_rows:
        league_id = row["league_id"]
        all_leagues[league_id] = row["league_name"]
        sleeper_id = row.get("sleeper_id", "")
        if not sleeper_id:
            continue
        key = (league_id, sleeper_id)
        item = totals.setdefault(key, {
            "league_id": league_id, "league_name": row["league_name"],
            "sleeper_id": sleeper_id, "name": row["player_name"],
            "position": row["position"], "season_surplus": {}, "season_starter": {},
            "weeks_by_season": {}, "active_seasons": 0,
        })
        item["season_surplus"][row["season"]] = _number(row["season_surplus"]) or 0.0
        item["season_starter"][row["season"]] = _number(row.get("season_vs_median_starter")) or 0.0
        item["weeks_by_season"][row["season"]] = int(row.get("weeks_with_stats") or 0)

    for item in totals.values():
        item["active_seasons"] = sum(1 for year in target_seasons if item["weeks_by_season"].get(year, 0) > 0)
        item["weeks_in_period"] = sum(item["weeks_by_season"].get(year, 0) for year in target_seasons)
        item["surplus_3yr"] = round(sum(item["season_surplus"].get(year, 0.0) for year in target_seasons), 2)
        item["surplus_latest"] = round(item["season_surplus"].get(str(latest_complete), 0.0), 2)
        item["surplus_current"] = round(item["season_surplus"].get(str(current_season), 0.0), 2)
        item["current_weeks"] = item["weeks_by_season"].get(str(current_season), 0)
        item["surplus_current_per_week"] = round(
            item["surplus_current"] / item["current_weeks"], 3
        ) if item["current_weeks"] else None
        item["surplus_per_week"] = round(
            item["surplus_3yr"] / item["weeks_in_period"], 3
        ) if item["weeks_in_period"] else None
        item["starter_3yr"] = round(sum(item["season_starter"].get(year, 0.0) for year in target_seasons), 2)
        item["starter_latest"] = round(item["season_starter"].get(str(latest_complete), 0.0), 2)
        item["starter_current"] = round(item["season_starter"].get(str(current_season), 0.0), 2)
        item["starter_current_per_week"] = round(
            item["starter_current"] / item["current_weeks"], 3
        ) if item["current_weeks"] else None
        item["starter_per_week"] = round(
            item["starter_3yr"] / item["weeks_in_period"], 3
        ) if item["weeks_in_period"] else None
        item["median_starters_latest"] = starter_counts.get(
            (item["league_id"], item["position"]), {}
        ).get("latest")
        item["median_starters_3yr"] = starter_counts.get(
            (item["league_id"], item["position"]), {}
        ).get("3yr")
        item["median_starters_current"] = starter_counts.get(
            (item["league_id"], item["position"]), {}
        ).get("current")

    market_rows = _read_csv(Path(market_path)) if Path(market_path).exists() else []
    assets = {}
    for row in market_rows:
        league_id = str(row.get("league_id", ""))
        all_leagues[league_id] = row.get("league_name") or all_leagues.get(league_id, league_id)
        market_value = _number(row.get("market_value"))
        if market_value is None:
            continue
        kind = row.get("asset_type") or ("pick" if row.get("position") == "PICK" else "player")
        asset_key = (league_id, kind, row.get("sleeper_id") or row.get("asset_id") or row.get("asset_name"))
        item = assets.setdefault(asset_key, {
            "league_id": league_id, "league_name": row.get("league_name", ""),
            "asset_type": kind, "sleeper_id": str(row.get("sleeper_id", "")),
            "name": row.get("asset_name", ""), "position": row.get("position", ""),
            "market_value": market_value, "market_rank": _number(row.get("overall_rank")),
            "position_rank": _number(row.get("position_rank")),
            "trend_30_day": _number(row.get("trend_30_day")),
        })

    player_rows = []
    for key, item in totals.items():
        market = assets.get((key[0], "player", key[1]))
        if market:
            item.update({name: market.get(name) for name in ("market_value", "market_rank", "position_rank")})
        else:
            item.update({"market_value": None, "market_rank": None, "position_rank": None})
        item["asset_type"] = "player"
        player_rows.append(item)

    # Include currently valued players without an NFL production row, such as incoming rookies.
    for asset in assets.values():
        if asset["asset_type"] != "player" or not asset["sleeper_id"]:
            continue
        key = (asset["league_id"], asset["sleeper_id"])
        if key not in totals:
            player_rows.append({
                **asset, "season_surplus": {}, "season_starter": {}, "weeks_by_season": {}, "active_seasons": 0,
                "weeks_in_period": 0, "surplus_3yr": None, "surplus_latest": None,
                "surplus_current": None, "surplus_per_week": None,
                "surplus_current_per_week": None,
                "starter_3yr": None, "starter_latest": None, "starter_current": None,
                "starter_per_week": None, "starter_current_per_week": None,
                "median_starters_latest": starter_counts.get(
                    (asset["league_id"], asset["position"]), {}
                ).get("latest"), "median_starters_3yr": starter_counts.get(
                    (asset["league_id"], asset["position"]), {}
                ).get("3yr"), "median_starters_current": starter_counts.get(
                    (asset["league_id"], asset["position"]), {}
                ).get("current"), "asset_type": "player",
            })

    known_rows = {(row["league_id"], str(row.get("sleeper_id", ""))) for row in player_rows}
    for league_id, ids in roster_ids.items():
        for sleeper_id in ids:
            key = (league_id, sleeper_id)
            if key in known_rows:
                continue
            player = player_map.get(sleeper_id, {})
            name = player.get("full_name") or " ".join(filter(None, (player.get("first_name"), player.get("last_name"))))
            if not name:
                continue
            market = assets.get((league_id, "player", sleeper_id))
            player_rows.append({
                "league_id": league_id, "league_name": all_leagues.get(league_id, league_id),
                "sleeper_id": sleeper_id, "name": name, "position": player.get("position", ""),
                "asset_type": "player", "market_value": market.get("market_value") if market else None,
                "market_rank": market.get("market_rank") if market else None,
                "position_rank": market.get("position_rank") if market else None,
                "trend_30_day": market.get("trend_30_day") if market else None,
                "active_seasons": 0, "weeks_in_period": 0,
                "surplus_3yr": None, "surplus_latest": None, "surplus_current": None,
                "surplus_per_week": None, "starter_3yr": None, "starter_latest": None,
                "surplus_current_per_week": None, "starter_current": None,
                "starter_per_week": None, "starter_current_per_week": None,
                "median_starters_latest": starter_counts.get((league_id, player.get("position", "")), {}).get("latest"),
                "median_starters_3yr": starter_counts.get((league_id, player.get("position", "")), {}).get("3yr"),
                "median_starters_current": starter_counts.get((league_id, player.get("position", "")), {}).get("current"),
            })
            known_rows.add(key)

    # Keep the live comparison focused on players with production in the selected
    # period, plus currently valued market assets (including incoming rookies).
    rostered_assets = {
        (league_id, sleeper_id)
        for league_id, ids in roster_ids.items()
        for sleeper_id in ids
    }
    for row in player_rows:
        key = (row.get("league_id"), str(row.get("sleeper_id", "")))
        if key in acquisition_labels:
            row["acquisition"] = acquisition_labels[key]
        elif key in rostered_assets and acquisition_complete.get(key[0], False):
            row["acquisition"] = "FA"
        else:
            row["acquisition"] = ""
    player_rows = [
        row for row in player_rows
        if row.get("market_value") is not None
        or (row.get("league_id"), str(row.get("sleeper_id", ""))) in rostered_assets
        or (row.get("surplus_latest") is not None and row["surplus_latest"] > 0)
        or (row.get("surplus_current") is not None and row["surplus_current"] > 0)
    ]

    for metric in (
        "surplus_3yr", "surplus_latest", "surplus_current", "surplus_per_week",
        "surplus_current_per_week", "starter_3yr", "starter_latest", "starter_current",
        "starter_per_week", "starter_current_per_week",
        "median_starters_latest", "median_starters_3yr", "median_starters_current",
    ):
        _percentiles(player_rows, metric, ("league_id", "position"))
    # Ranks are computed within each league and position, preserving the source's format-specific market ranks.
    market_groups = defaultdict(list)
    for row in player_rows:
        if row.get("position_rank") is not None:
            market_groups[(row["league_id"], row["position"])].append(row)
    for group in market_groups.values():
        ordered = sorted(group, key=lambda item: item["position_rank"])
        for rank, row in enumerate(ordered, 1):
            row["market_percentile"] = round(100 * (len(ordered) - rank) / max(len(ordered) - 1, 1), 1)

    pick_rows = [asset for asset in assets.values() if asset["asset_type"] == "pick"]
    pick_rows.sort(key=lambda item: (item["league_name"], item.get("market_rank") or 999999))
    rows = player_rows + pick_rows
    keep = {
        "league_id", "league_name", "sleeper_id", "name", "position", "asset_type",
        "acquisition",
        "market_value", "market_rank", "position_rank", "trend_30_day", "active_seasons",
        "weeks_in_period", "surplus_3yr", "surplus_latest", "surplus_current", "surplus_per_week",
        "surplus_current_per_week", "starter_3yr", "starter_latest", "starter_current",
        "starter_per_week", "starter_current_per_week",
        "median_starters_latest", "median_starters_3yr", "median_starters_current",
        "surplus_3yr_rank", "surplus_3yr_percentile", "surplus_latest_rank",
        "surplus_latest_percentile", "surplus_current_rank", "surplus_current_percentile",
        "surplus_per_week_rank", "surplus_per_week_percentile",
        "surplus_current_per_week_rank", "surplus_current_per_week_percentile",
        "starter_3yr_rank", "starter_3yr_percentile", "starter_latest_rank",
        "starter_latest_percentile", "starter_current_rank", "starter_current_percentile",
        "starter_per_week_rank", "starter_per_week_percentile",
        "starter_current_per_week_rank", "starter_current_per_week_percentile",
        "market_percentile",
    }
    rows = [{name: row.get(name) for name in keep if name in row} for row in rows]
    return {
        "league_options": sorted(
            ({"id": league_id, "name": name, "teams": league_teams.get(league_id)} for league_id, name in all_leagues.items()),
            key=lambda item: item["name"],
        ),
        "rows": rows,
        "period": {"first_season": first_season, "latest_complete": latest_complete,
                   "current_season": current_season, "current_week": current_week},
        "starter_counts": {
            league_id: {
                position: counts
                for (count_league, position), counts in starter_counts.items()
                if count_league == league_id
            }
            for league_id in all_leagues
        },
        "rookie_pick_outcomes": build_rookie_pick_outcomes(
            raw_path, season_path, baseline_path, latest_complete, market_path
        ),
        "market_available": bool(market_rows),
        "market_update": market_rows[0].get("snapshot_at") if market_rows else None,
        "acquisition_available": bool(acquisition_complete) and all(acquisition_complete.values()),
    }


def _render_html(data):
    embedded = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Player and Market Comparison</title>
<style>
:root{color-scheme:light dark;--bg:#10151d;--panel:#18212d;--ink:#eef3f9;--muted:#aab7c7;--line:#334254;--blue:#68b5ff;--orange:#ffb454;--green:#61d9a2;--red:#ff8282;--round1:#68b5ff;--round2:#61d9a2;--round3:#ffb454;--round4:#ff8282;--round5:#c9a0ff;--crosshair:#d8b4fe}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,sans-serif}main{max-width:1280px;margin:auto;padding:28px 22px 48px}h1{font-size:clamp(25px,4vw,38px);letter-spacing:-.03em;margin:0 0 6px}.sub{color:var(--muted);margin:0 0 20px}.attribution{font-size:12px;color:var(--muted);margin-top:14px}.controls{display:flex;gap:12px;flex-wrap:wrap;align-items:end;background:var(--panel);padding:14px;border-radius:14px;margin:16px 0}label{display:grid;gap:4px;color:var(--muted);font-size:12px}select{background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:9px 12px;font:inherit;min-width:160px}.layout{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(300px,1fr);gap:16px}.card{background:var(--panel);border-radius:14px;padding:16px;min-width:0}.card h2{font-size:17px;margin:0 0 3px}.hint{color:var(--muted);font-size:12px;margin:0 0 12px}.chart-wrap{width:100%;overflow:hidden}.chart{width:100%;height:auto;display:block}.axis{stroke:var(--line);stroke-width:1}.pick-chart-scroll{max-height:520px;overflow:auto;border:1px solid var(--line);border-radius:10px}.pick-chart-scroll svg{min-width:760px}.summary-grid{display:grid;grid-template-columns:repeat(4,minmax(120px,1fr));gap:10px;margin:12px 0}.summary-stat{background:var(--bg);padding:12px;border-radius:10px}.summary-stat span{display:block;color:var(--muted);font-size:11px}.summary-stat strong{display:block;font-size:18px;margin-top:3px}.median-line{stroke:var(--crosshair);stroke-width:2;stroke-dasharray:6 5;opacity:.95}.reference-label{fill:var(--crosshair);font-size:11px;font-weight:600}.tick{fill:var(--muted);font-size:11px}.axis-title{fill:var(--muted);font-size:12px}.dot{cursor:pointer;stroke:var(--bg);stroke-width:1.4}.dot:hover,.dot:focus{stroke:var(--ink);stroke-width:2.5;outline:none}.player-highlight-label{fill:var(--ink);font-size:13px;font-weight:700;paint-order:stroke;stroke:var(--panel);stroke-width:4px;stroke-linejoin:round;pointer-events:none}.dot-label{fill:var(--ink);font-size:10px;pointer-events:none}.zero{stroke:var(--muted);stroke-dasharray:4 5;opacity:.5}.status{padding:10px 12px;border-radius:9px;background:var(--bg);color:var(--muted);font-size:13px;margin-bottom:12px}.status.ready{color:var(--green)}.status.pending{color:var(--orange)}.legend{display:flex;gap:14px;flex-wrap:wrap;color:var(--muted);font-size:12px;margin:10px 0}.swatch{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}.table-wrap{overflow:auto;max-height:620px}table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:8px 7px;border-bottom:1px solid var(--line);white-space:nowrap}th{position:sticky;top:0;background:var(--panel);color:var(--muted);font-weight:500}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}.tag{font-size:11px;color:var(--muted)}.empty{color:var(--muted);text-align:center;padding:34px 12px}.metric{color:var(--blue);font-weight:600}@media(max-width:850px){.layout{grid-template-columns:1fr}}@media(max-width:520px){main{padding:18px 12px 32px}.controls{gap:8px}select{min-width:130px}}
</style></head><body><main>
<h1>Player and Market Comparison</h1><p class="sub">Compare recent NFL production in your league's scoring format with current dynasty market perception.</p><p class="hint" id="coverage"></p>
<div class="status" id="status" role="status"></div>
<div class="controls"><label>League<select id="league"></select></label><label>Chart/table position<select id="position"><option value="ALL">All positions</option><option>QB</option><option>RB</option><option>WR</option><option>TE</option></select></label><label>Measure<select id="measure"><option value="surplus">Points above replacement</option><option value="starter">Points vs. median starter</option></select></label><label>Production window<select id="window"><option value="3yr">Three-season total</option><option value="latest">Latest complete season</option><option value="current">Current season to date</option><option value="per_week">Three-season average per stat week</option><option value="current_per_week">Current season average per stat week</option></select></label></div>
<div class="status" id="metric-help" role="note"></div>
<div class="layout"><section class="card"><h2>Market rank vs. production percentile</h2><p class="hint" id="chart-hint"></p><div class="chart-wrap"><svg class="chart" id="chart" viewBox="0 0 720 480" role="img" aria-label="Scatterplot comparing FantasyCalc overall market rank to historical production percentile within position"></svg></div><div class="legend"><span><i class="swatch" style="background:var(--blue)"></i>QB</span><span><i class="swatch" style="background:var(--green)"></i>RB</span><span><i class="swatch" style="background:var(--orange)"></i>WR</span><span><i class="swatch" style="background:var(--red)"></i>TE</span></div></section>
<section class="card"><h2>Players</h2><p class="hint" id="table-hint"></p><label>Find a player <input id="player-search" type="search" placeholder="Search name"></label><p class="hint" id="player-count"></p><div class="table-wrap"><table><thead><tr><th>Player</th><th>Pos</th><th>League entry</th><th class="num">Market value</th><th class="num">Market rank</th><th class="num" id="metric-heading">Selected metric</th><th class="num">Production rank</th><th class="num">Seasons</th></tr></thead><tbody id="players"></tbody></table></div></section></div>
<section class="card" style="margin-top:16px"><h2>Rookie picks</h2><p class="hint">Market values are displayed independently; picks have no NFL production surplus.</p><div class="table-wrap"><table><thead><tr><th>Pick</th><th class="num">Market value</th><th class="num">Overall rank</th><th class="num">30-day trend</th></tr></thead><tbody id="picks"></tbody></table></div></section>
<section class="card" style="margin-top:16px"><h2>Historical rookie pick production</h2><p class="hint">Each pick is scored by what the player selected at that slot produced in this league’s scoring format. Only completed NFL seasons count toward a selected window; players with no stats count as zero points against the season baseline.</p><div class="controls"><label>Rookie pick<select id="rookie-slot"></select></label><label>Outcome window<select id="rookie-horizon"><option value="1">First NFL season</option><option value="2">First 2 NFL seasons</option><option value="3">First 3 NFL seasons</option></select></label><label>Summary metric<select id="rookie-metric"><option value="surplus">Points above replacement</option><option value="starter">Points vs. median starter</option><option value="market">FantasyCalc value of players picked</option></select></label><label id="market-year-control">Current pick quote year<select id="rookie-market-year"></select></label></div><p class="hint" id="rookie-chart-help">Each row is a pick slot across all rounds. The dot is the average; the bar spans the middle 50% of outcomes. Round colors remain consistent across the chart.</p><div class="pick-chart-scroll"><svg class="chart" id="rookie-chart" viewBox="0 0 760 360" role="img" aria-label="Comparison of rookie pick outcomes and market values by round and slot"></svg></div><div class="legend" id="rookie-round-legend"></div><div class="summary-grid"><div class="summary-stat"><span>Cohort sample / quote</span><strong id="rookie-sample">—</strong></div><div class="summary-stat"><span>Average / quote</span><strong id="rookie-average">—</strong></div><div class="summary-stat"><span>Median / quote</span><strong id="rookie-median">—</strong></div><div class="summary-stat"><span>Middle 50% range</span><strong id="rookie-range">—</strong></div></div><p class="hint" id="rookie-note"></p><p class="hint" id="rookie-current-pick-quote"></p><h3 class="pick-table-title">Historical outcomes for selected slot</h3><div class="table-wrap"><table><thead><tr><th>Draft class</th><th>Player selected</th><th>Pos</th><th class="num">Points above replacement</th><th class="num">Points vs. median starter</th><th class="num">FantasyCalc player value now</th></tr></thead><tbody id="rookie-outcomes"></tbody></table></div></section>
<p class="hint" id="relevance-note"></p>
<p class="hint" id="acquisition-help"></p>
<p class="attribution" id="attribution">Market data and derived comparisons: <a href="https://fantasycalc.com/" target="_blank" rel="noopener">FantasyCalc</a>. Historical player production: nflverse.</p></main>
<script id="comparison-data" type="application/json">""" + embedded + """</script>
<script>
const data=JSON.parse(document.getElementById('comparison-data').textContent),ns='http://www.w3.org/2000/svg';
const colors={QB:'var(--blue)',RB:'var(--green)',WR:'var(--orange)',TE:'var(--red)'};
const league=document.getElementById('league'),position=document.getElementById('position'),measureSelect=document.getElementById('measure'),windowSelect=document.getElementById('window'),playerSearch=document.getElementById('player-search');
const rookieSlot=document.getElementById('rookie-slot'),rookieHorizon=document.getElementById('rookie-horizon'),rookieMetric=document.getElementById('rookie-metric'),marketYearSelect=document.getElementById('rookie-market-year');
const windowDescriptions={'3yr':`Three-season total sums the player's yearly results across ${data.period.first_season}–${data.period.latest_complete}. Only seasons with an NFL stat record are included.`,latest:`Latest complete season is the player's result for ${data.period.latest_complete}; the current partial season is excluded.`,current:`Current season to date covers ${data.period.current_season} through week ${data.period.current_week}. These partial-season totals change as more weeks are added and should not be compared as full-season totals.`,per_week:'Three-season average per stat week divides the three-season total by weeks with a recorded player stat line. It shows typical impact when active, not durability or full-season value.',current_per_week:`Current-season average per stat week divides the ${data.period.current_season}-to-date measure through week ${data.period.current_week} by that player's weeks with a recorded stat line. It shows average impact per recorded week, not durability or a full-season projection.`};
for(const item of data.league_options){const option=document.createElement('option');option.value=item.id;option.textContent=item.name;league.append(option)}
document.querySelector('#window option[value="current"]').textContent=`${data.period.current_season} to date (through week ${data.period.current_week})`;
document.querySelector('#window option[value="current_per_week"]').textContent=`${data.period.current_season} average per stat week (through week ${data.period.current_week})`;
document.getElementById('coverage').textContent=`Data coverage: ${data.period.first_season}–${data.period.latest_complete} complete seasons, plus ${data.period.current_season} through NFL week ${data.period.current_week}.`;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=(v,d=1)=>v==null||!Number.isFinite(Number(v))?'—':Number(v).toLocaleString(undefined,{maximumFractionDigits:d});
function renderRookieOutcomes(){
 const horizon=rookieHorizon.value,metric=rookieMetric.value,leagueId=league.value;
 const all=data.rookie_pick_outcomes.filter(r=>r.league_id===leagueId);
 const marketSelect=document.getElementById('rookie-market-year');
 const marketAssets=data.rows.filter(r=>r.asset_type==='pick'&&r.league_id===leagueId).map(r=>{const m=r.name.match(/^(\d{4})\s+(\d+)(?:st|nd|rd|th)(?:\s+\((Early|Mid|Late)\))?$/i);return m?{year:Number(m[1]),round:Number(m[2]),stage:m[3]||'',value:Number(r.market_value),name:r.name}:null}).filter(Boolean);
 const years=[...new Set(marketAssets.map(r=>r.year))].sort((a,b)=>a-b),previousYear=marketSelect.value;marketSelect.replaceChildren();for(const year of years){const option=document.createElement('option');option.value=String(year);option.textContent=String(year);marketSelect.append(option)}marketSelect.value=years.map(String).includes(previousYear)?previousYear:String(years[0]||'');
 const teams=Number((data.league_options.find(l=>l.id===leagueId)||{}).teams)||Math.max(1,...all.map(r=>Number(r.teams)||0));
 const marketValue=(slot)=>{const [round,slotIndex]=slot.split('.').map(Number);if(!marketYearSelect.value)return null;const earlyEnd=Math.ceil(teams/3),midEnd=Math.ceil(teams*2/3),stage=slotIndex<=earlyEnd?'Early':slotIndex<=midEnd?'Mid':'Late';const year=Number(marketYearSelect.value),specific=marketAssets.find(r=>r.year===year&&r.round===round&&r.stage.toLowerCase()===stage.toLowerCase()),generic=marketAssets.find(r=>r.year===year&&r.round===round&&!r.stage);return specific?.value??generic?.value??null};
 const slotsSet=new Set(all.map(r=>r.slot));if(metric==='market'&&teams){const maxRound=Math.max(0,...marketAssets.map(r=>r.round));for(let round=1;round<=maxRound;round++)for(let slot=1;slot<=teams;slot++)slotsSet.add(`${round}.${String(slot).padStart(2,'0')}`)}
 const slots=[...slotsSet].sort((a,b)=>{const [ar,ap]=a.split('.').map(Number),[br,bp]=b.split('.').map(Number);return ar-br||ap-bp});const previous=rookieSlot.value;rookieSlot.replaceChildren();for(const slot of slots){const option=document.createElement('option');option.value=slot;option.textContent=slot;rookieSlot.append(option)}rookieSlot.value=slots.includes(previous)?previous:(slots.includes('1.03')?'1.03':slots[0]||'');
 const picks=all.filter(r=>r.slot===rookieSlot.value),complete=picks.filter(r=>r.outcomes[horizon]!=null),priced=picks.filter(r=>r.player_market_value!=null),values=(metric==='market'?priced.map(r=>r.player_market_value):complete.map(r=>r.outcomes[horizon][metric==='starter'?'starter':'surplus'])).sort((a,b)=>a-b),median=values.length?(values.length%2?values[(values.length-1)/2]:(values[values.length/2-1]+values[values.length/2])/2):null,quantile=q=>values.length?values[Math.round((values.length-1)*q)]:null;
 const selectedMarketValue=marketValue(rookieSlot.value);document.getElementById('rookie-sample').textContent=metric==='market'?`${priced.length} priced / ${picks.length} picks`:`${complete.length} / ${picks.length}`;document.getElementById('rookie-average').textContent=values.length?num(values.reduce((a,b)=>a+b,0)/values.length,metric==='market'?0:1):'—';document.getElementById('rookie-median').textContent=median==null?'—':num(median,metric==='market'?0:1);document.getElementById('rookie-range').textContent=values.length?`${num(quantile(.25),metric==='market'?0:1)} to ${num(quantile(.75),metric==='market'?0:1)}`:'—';
 const completedYears=[...new Set(complete.map(r=>r.draft_year))].sort(),note=document.getElementById('rookie-note');note.textContent=metric==='market'?`Current FantasyCalc player values for players selected at this slot; ${priced.length} of ${picks.length} recorded picks have a current quote. Unpriced players are omitted from this distribution. The selected pick’s own market quote is shown below the summary and beside the cohort table.`:complete.length?`Completed ${horizon}-season outcomes across draft classes ${completedYears.join(', ')}. The denominator shows completed outcomes / recorded historical picks at this slot; newer classes are excluded until the full window is complete. Small samples are descriptive, not stable projections. Outcomes use this league’s current settings and seasonal baselines.`:`No complete ${horizon}-season outcomes for ${rookieSlot.value||'this slot'} yet. ${picks.length?`${picks.length} recorded picks exist, but their full window is not complete.`:'No rookie draft history is loaded for this league.'}`;
 const rounds=[...new Set(slots.map(slot=>Number(slot.split('.')[0])))].sort((a,b)=>a-b),roundColor=round=>`var(--round${Math.min(round,5)})`;document.getElementById('rookie-round-legend').innerHTML=rounds.map(round=>`<span><i class="swatch" style="background:${roundColor(round)}"></i>Round ${round}</span>`).join('');document.getElementById('rookie-chart-help').textContent=metric==='market'?`Each row shows current FantasyCalc values for players picked at that historical slot; the dot is the mean and the bar spans the middle 50%. Unpriced players are excluded. Round colors are consistent and all rows share one market-value scale.`:`Each row is a pick slot across all rounds. The dot is the cohort average; the bar spans the middle 50% of outcomes. Round colors are consistent, and all rounds share one points scale.`;
 const chartGroups=slots.map(slot=>{const rows=metric==='market'?all.filter(r=>r.slot===slot&&r.player_market_value!=null):all.filter(r=>r.slot===slot&&r.outcomes[horizon]!=null),vals=metric==='market'?rows.map(r=>r.player_market_value).sort((a,b)=>a-b):rows.map(r=>r.outcomes[horizon][metric]).sort((a,b)=>a-b);return vals.length?{slot,round:Number(slot.split('.')[0]),vals,mean:vals.reduce((a,b)=>a+b,0)/vals.length,q1:vals[Math.round((vals.length-1)*.25)],q3:vals[Math.round((vals.length-1)*.75)]}:null}).filter(Boolean);
 const chart=document.getElementById('rookie-chart');chart.replaceChildren();const cw=760,ch=Math.max(230,chartGroups.length*27+80),cm={l:76,r:62,t:18,b:45},cpw=cw-cm.l-cm.r,cph=ch-cm.t-cm.b;chart.setAttribute('viewBox',`0 0 ${cw} ${ch}`);const chartAdd=(tag,attrs,text='')=>{const el=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))el.setAttribute(k,v);if(text)el.textContent=text;chart.append(el);return el};
 if(chartGroups.length){let low=Math.min(0,...chartGroups.map(g=>g.q1)),high=Math.max(0,...chartGroups.map(g=>g.q3));if(low===high){low-=1;high+=1}const pad=(high-low)*.06;low-=pad;high+=pad;const x=value=>cm.l+cpw*(value-low)/(high-low),zeroX=x(0),rowH=cph/chartGroups.length;chartGroups.forEach((g,i)=>{const y=cm.t+rowH*(i+.5),selected=g.slot===rookieSlot.value;chartAdd('rect',{x:cm.l,y:y-rowH*.48,width:cpw,height:rowH*.96,fill:roundColor(g.round),opacity:selected ? .11 : ((g.round%2)?'.035':'.07')})});for(let i=0;i<=4;i++){const value=low+(high-low)*i/4,px=x(value);chartAdd('line',{x1:px,y1:cm.t,x2:px,y2:cm.t+cph,class:'axis'});chartAdd('text',{x:px,y:ch-22,'text-anchor':'middle',class:'tick'},num(value,0))}chartAdd('line',{x1:zeroX,y1:cm.t,x2:zeroX,y2:cm.t+cph,class:'zero'});chartGroups.forEach((g,i)=>{const y=cm.t+rowH*(i+.5),selected=g.slot===rookieSlot.value,color=roundColor(g.round);chartAdd('text',{x:cm.l-10,y:y+4,'text-anchor':'end',class:'tick',fill:color,'font-weight':selected?'700':'500'},g.slot);chartAdd('line',{x1:x(g.q1),y1:y,x2:x(g.q3),y2:y,stroke:color,'stroke-width':selected?8:5,'stroke-linecap':'round'});chartAdd('circle',{cx:x(g.mean),cy:y,r:selected?7:5,fill:color,stroke:selected?'var(--ink)':'var(--panel)','stroke-width':selected?2.5:1.5});chartAdd('text',{x:cw-8,y:y+4,'text-anchor':'end',class:'tick'},`n=${g.vals.length}`)});chartAdd('text',{x:cm.l+cpw/2,y:ch-3,'text-anchor':'middle',class:'axis-title'},metric==='market'?'Current FantasyCalc player value':metric==='starter'?'Cumulative points vs. median starter':`Cumulative points above replacement`)}else{chartAdd('text',{x:cw/2,y:ch/2,'text-anchor':'middle',class:'axis-title'},metric==='market'?'No priced historical players are available for these pick slots.':`No completed pick outcomes for this window.`)}
 document.getElementById('rookie-current-pick-quote').textContent=selectedMarketValue==null?`FantasyCalc current pick quote for ${marketYearSelect.value||'the selected year'} ${rookieSlot.value}: unavailable.`:`FantasyCalc current pick quote: ${marketYearSelect.value} ${rookieSlot.value} · ${num(selectedMarketValue,0)}. Early/Mid/Late quotes are mapped to slot thirds; generic round values are used when tier quotes are unavailable.`;const tbody=document.getElementById('rookie-outcomes');tbody.innerHTML=complete.sort((a,b)=>a.draft_year-b.draft_year).map(r=>`<tr><td>${r.draft_year}</td><td>${esc(r.player_name)}</td><td>${esc(r.position||'—')}</td><td class="num">${num(r.outcomes[horizon].surplus,1)}</td><td class="num">${num(r.outcomes[horizon].starter,1)}</td><td class="num">${num(r.player_market_value,0)}</td></tr>`).join('')||'<tr><td colspan="6" class="empty">No completed pick outcomes for this window.</td></tr>';
}
function render(){const lid=league.value,pos=position.value,window=windowSelect.value,measure=measureSelect.value,metric=measure==='starter'?(window==='current_per_week'?'starter_current_per_week':`starter_${window}`):(window==='3yr'?'surplus_3yr':window==='latest'?'surplus_latest':window==='current'?'surplus_current':window==='current_per_week'?'surplus_current_per_week':'surplus_per_week');
 const players=data.rows.filter(r=>r.asset_type==='player'&&r.league_id===lid&&(pos==='ALL'||r.position===pos));
 const valued=players.filter(r=>r.market_percentile!=null&&r[metric+'_percentile']!=null);
 const chartRows=[...valued].sort((a,b)=>(a.market_rank??Infinity)-(b.market_rank??Infinity)).slice(0,50);
 const marketReady=data.market_available;
 const status=document.getElementById('status');
 status.className='status '+(marketReady?'ready':'pending');
 status.textContent=marketReady?`Market snapshot: ${data.market_update||'available'} · ${valued.length} players match; chart shows ${chartRows.length} top market-ranked players.`:'Historical production is ready. FantasyCalc market values will populate this comparison after the first permitted refresh.';
 const countKey=window==='latest'?'latest':(window==='current'||window==='current_per_week')?'current':'3yr', counts=data.starter_counts[lid]||{};
 const starterCount=pos==='ALL'?Object.entries(counts).map(([p,c])=>`${p}: ${num(c[countKey],0)}`).join(' · '):`${num((counts[pos]||{})[countKey],0)} ${pos} starters`;
 const measureHelp=measure==='starter'?`Points vs. median starter compares each season's total fantasy points with the median full-season total among the top N players at that position, where N is the league's dedicated starting slots (${starterCount}). FLEX and SUPER_FLEX are excluded from this benchmark, so a 10-team, 2-WR league compares against its top 20 WRs. They remain included in the replacement baseline. Positive means above the median positional starter; negative means below. This is still points, not wins.`:`Points above replacement (surplus) = a player's fantasy points minus the replacement-level score for that position in this league's lineup format. Positive means above that baseline; negative means below. It measures lineup value above a waiver-level substitute, not wins.`;
 document.getElementById('metric-help').textContent=measureHelp+' '+windowDescriptions[window];
 document.getElementById('relevance-note').textContent='Included players are currently rostered in this league, listed in FantasyCalc’s current market set, or had positive points above replacement in the latest complete season or current season to date. Older, unrostered players without current market value are left out.';
 document.getElementById('acquisition-help').textContent=data.acquisition_available?'League entry shows the player’s first recorded league draft slot: Startup or Rookie year and pick. FA means no selection was found in the complete league draft history.':'League entry is pending. Run sync-acquisitions to load historical drafts; unmatched players will remain blank until the league history is complete.';
 document.getElementById('chart-hint').textContent=`Showing up to 50 players by FantasyCalc overall market rank. The crosshair divides the plot at median market rank and the 50th production percentile, creating four comparison quadrants. Hover or keyboard-focus a point to see the player's name. Window: ${windowSelect.options[windowSelect.selectedIndex].text}.`;
 const svg=document.getElementById('chart');svg.replaceChildren();const W=720,H=480,m={l:64,r:24,t:24,b:60},pw=W-m.l-m.r,ph=H-m.t-m.b;
 const add=(tag,attrs,parent=svg,text='')=>{const el=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))el.setAttribute(k,v);if(text)el.textContent=text;parent.append(el);return el};
 const rankX=index=>m.l+pw*(chartRows.length<2?.5:1-index/(chartRows.length-1));
 const tickIndexes=[...new Set([0,Math.round((chartRows.length-1)/4),Math.round((chartRows.length-1)/2),Math.round(3*(chartRows.length-1)/4),chartRows.length-1].filter(i=>i>=0&&i<chartRows.length))];for(const index of tickIndexes){const x=rankX(index),rank=chartRows[index]?.market_rank;add('line',{x1:x,y1:m.t,x2:x,y2:m.t+ph,class:'axis'});add('text',{x,y:H-34,'text-anchor':'middle',class:'tick'},svg,rank==null?'—':String(rank))}
 for(let value=0;value<=100;value+=20){const y=m.t+ph*(1-value/100);add('line',{x1:m.l,y1:y,x2:m.l+pw,y2:y,class:'axis'});add('text',{x:m.l-10,y:y+4,'text-anchor':'end',class:'tick'},svg,String(value))}const medianProductionY=m.t+ph*.5;add('line',{x1:m.l,y1:medianProductionY,x2:m.l+pw,y2:medianProductionY,class:'median-line'});add('text',{x:m.l+pw-4,y:medianProductionY-7,'text-anchor':'end',class:'reference-label'},svg,'50th percentile');if(chartRows.length){const medianMarketX=rankX((chartRows.length-1)/2);add('line',{x1:medianMarketX,y1:m.t,x2:medianMarketX,y2:m.t+ph,class:'median-line'});add('text',{x:medianMarketX+6,y:m.t+13,'text-anchor':'start',class:'reference-label'},svg,'Median shown rank')}
 add('text',{x:m.l+pw/2,y:H-7,'text-anchor':'middle',class:'axis-title'},svg,'FantasyCalc overall market rank (1 is best)');add('text',{x:17,y:m.t+ph/2,transform:`rotate(-90 17 ${m.t+ph/2})`,'text-anchor':'middle',class:'axis-title'},svg,'Production percentile within position');
 if(chartRows.length){let activeLabel=null,activeDot=null;chartRows.forEach((r,index)=>{const x=rankX(index),y=m.t+ph*(1-r[metric+'_percentile']/100);const dot=add('circle',{cx:x,cy:y,r:6,fill:colors[r.position]||'var(--muted)',class:'dot',tabindex:'0'});const title=document.createElementNS(ns,'title');title.textContent=`${r.name} (${r.position}) · FantasyCalc overall rank ${num(r.market_rank,0)} · production ${r[metric+'_percentile']}th percentile within position · ${num(r[metric])} ${measure==='starter'?'points vs. median starter':'points above replacement'}`;dot.append(title);const hideLabel=()=>{if(activeDot===dot){dot.setAttribute('r','6');activeDot=null;if(activeLabel){activeLabel.remove();activeLabel=null}}};const showLabel=()=>{if(activeDot&&activeDot!==dot)activeDot.setAttribute('r','6');if(activeLabel)activeLabel.remove();activeDot=dot;dot.setAttribute('r','8');const left=x>m.l+pw/2,tx=x+(left?-10:10),ty=y<m.t+48?y+23:y-11;activeLabel=add('text',{x:tx,y:ty,'text-anchor':left?'end':'start',class:'player-highlight-label'},svg,r.name)};dot.addEventListener('mouseenter',showLabel);dot.addEventListener('mouseleave',hideLabel);dot.addEventListener('focus',showLabel);dot.addEventListener('blur',hideLabel)})}
 else{add('text',{x:W/2,y:H/2-4,'text-anchor':'middle',class:'axis-title'},svg,marketReady?'No matched player rows for this filter yet.':'Market comparison will appear after FantasyCalc values are synced.');}
 const ranked=players.filter(r=>!playerSearch.value.trim()||r.name.toLowerCase().includes(playerSearch.value.trim().toLowerCase())).sort((a,b)=>(b[metric]??-Infinity)-(a[metric]??-Infinity));
 const coverageLabel=window==='current'?`${data.period.current_season} through NFL week ${data.period.current_week} (to date)`:window==='current_per_week'?`${data.period.current_season} through NFL week ${data.period.current_week}, averaged per player stat week`:window==='latest'?`${data.period.latest_complete} complete season`:window==='per_week'?`${data.period.first_season}–${data.period.latest_complete} complete seasons, averaged per stat week`:`${data.period.first_season}–${data.period.latest_complete} complete seasons`;
 document.getElementById('table-hint').textContent=`Sorted by selected measure · ${coverageLabel}`;
 document.getElementById('metric-heading').textContent=measure==='starter'?'Vs. median starter':'Above replacement';
 document.getElementById('player-count').textContent=`${ranked.length} players · scroll within the table to browse`;
 document.getElementById('players').innerHTML=ranked.map(r=>`<tr><td>${esc(r.name)}</td><td>${esc(r.position)}</td><td>${esc(r.acquisition||'—')}</td><td class="num">${num(r.market_value,0)}</td><td class="num">${num(r.market_rank,0)}</td><td class="num metric">${num(r[metric],2)}</td><td class="num">${num(r[metric+'_rank'],0)}</td><td class="num">${r.active_seasons||0}</td></tr>`).join('')||'<tr><td colspan="8" class="empty">No player records for this filter.</td></tr>';
 const picks=data.rows.filter(r=>r.asset_type==='pick'&&r.league_id===lid).sort((a,b)=>(a.market_rank??Infinity)-(b.market_rank??Infinity));
 document.getElementById('picks').innerHTML=picks.map(r=>`<tr><td>${esc(r.name)}</td><td class="num">${num(r.market_value,0)}</td><td class="num">${num(r.market_rank,0)}</td><td class="num">${r.trend_30_day==null?'—':num(r.trend_30_day,0)}</td></tr>`).join('')||'<tr><td colspan="4" class="empty">Rookie pick market values will appear after FantasyCalc is synced.</td></tr>'; renderRookieOutcomes();
}
for(const el of [league,position,measureSelect,windowSelect])el.addEventListener('change',render);playerSearch.addEventListener('input',render);for(const el of [rookieSlot,rookieHorizon,rookieMetric,marketYearSelect])el.addEventListener('change',renderRookieOutcomes);render();
</script></body></html>"""


def build_comparison_dashboard(season_path=SEASON_FILE, market_path=MARKET_FILE, output_path=OUTPUT_FILE, raw_path=RAW_DIR):
    data = build_comparison_data(season_path, market_path, raw_path)
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(_render_html(data), encoding="utf-8")
    return destination, len(data["rows"]), data["market_available"], data["period"]
