"""Build league-specific historical rookie-pick production cohorts."""

import csv
import json
from collections import defaultdict
from pathlib import Path


HORIZONS = (1, 2, 3)


def _read_csv(path):
    if not Path(path).exists():
        return []
    with Path(path).open("r", newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def build_rookie_pick_outcomes(raw_path, season_path, baseline_path, latest_complete, market_path=None):
    """Return each completed rookie pick with fixed-window outcomes under league settings.

    A player season with no recorded production contributes zero fantasy points and therefore
    negative replacement/starter-baseline points. That keeps non-producers in the cohort.
    """
    season_data = defaultdict(dict)
    season_baselines = defaultdict(dict)
    for row in _read_csv(season_path):
        league_id = str(row.get("league_id", ""))
        season = int(row.get("season") or 0)
        sleeper_id = str(row.get("sleeper_id", ""))
        position = row.get("position", "")
        if not league_id or not sleeper_id or not season:
            continue
        season_data[(league_id, sleeper_id)][season] = {
            "surplus": float(row.get("season_surplus") or 0),
            "starter": float(row.get("season_vs_median_starter") or 0),
            "name": row.get("player_name", ""),
            "position": position,
        }
        if position and row.get("season_points") not in (None, "") and row.get("season_vs_median_starter") not in (None, ""):
            # The shared benchmark is repeated on every player row; retain the first valid value.
            key = (league_id, season, position)
            season_baselines[key].setdefault(
                "starter", float(row["season_points"]) - float(row["season_vs_median_starter"])
            )

    replacement_totals = defaultdict(float)
    for row in _read_csv(baseline_path):
        try:
            key = (str(row["league_id"]), int(row["season"]), row["position"])
            replacement_totals[key] += float(row.get("replacement_points") or 0)
        except (KeyError, TypeError, ValueError):
            continue

    player_market_values = {}
    for row in _read_csv(market_path) if market_path else []:
        if row.get("asset_type") != "player" or not row.get("sleeper_id"):
            continue
        try:
            player_market_values[(str(row.get("league_id", "")), str(row["sleeper_id"]))] = float(row["market_value"])
        except (KeyError, TypeError, ValueError):
            continue

    outcomes = []
    for history_path in sorted(Path(raw_path).glob("sleeper_acquisitions_*.json")):
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        league_id = str(history.get("root_league_id", ""))
        if not league_id:
            continue
        for league_history in history.get("leagues", []):
            for entry in league_history.get("drafts", []):
                if entry.get("draft_kind") != "rookie":
                    continue
                draft = entry.get("draft", {})
                try:
                    draft_year = int(draft.get("season"))
                    rounds = int((draft.get("settings") or {}).get("rounds") or 0)
                    teams = int((draft.get("settings") or {}).get("teams") or 0)
                except (TypeError, ValueError):
                    continue
                if not teams:
                    continue
                for pick in entry.get("picks", []):
                    try:
                        round_number = int(pick.get("round"))
                        overall_pick = int(pick.get("pick_no"))
                    except (TypeError, ValueError):
                        continue
                    slot_in_round = overall_pick - (round_number - 1) * teams
                    if round_number < 1 or slot_in_round < 1 or slot_in_round > teams:
                        continue
                    metadata = pick.get("metadata") or {}
                    sleeper_id = str(pick.get("player_id") or metadata.get("player_id") or "")
                    if not sleeper_id:
                        continue
                    position = metadata.get("position", "")
                    player_name = " ".join(filter(None, (metadata.get("first_name"), metadata.get("last_name"))))
                    seasons = season_data.get((league_id, sleeper_id), {})
                    player_outcome = {
                        "league_id": league_id,
                        "league_name": league_history.get("drafts", [{}])[0].get("draft", {}).get("metadata", {}).get("name", "")
                        if league_history.get("drafts") else "",
                        "draft_year": draft_year,
                        "slot": "{}.{}".format(round_number, str(slot_in_round).zfill(2)),
                        "player_name": player_name or (seasons.get(draft_year, {}).get("name") or "Unknown player"),
                        "position": position or seasons.get(draft_year, {}).get("position", ""),
                        "player_market_value": player_market_values.get((league_id, sleeper_id)),
                        "outcomes": {},
                    }
                    for horizon in HORIZONS:
                        if draft_year + horizon - 1 > latest_complete:
                            player_outcome["outcomes"][str(horizon)] = None
                            continue
                        totals = {"surplus": 0.0, "starter": 0.0}
                        for season in range(draft_year, draft_year + horizon):
                            row = seasons.get(season)
                            if row:
                                totals["surplus"] += row["surplus"]
                                totals["starter"] += row["starter"]
                            elif player_outcome["position"]:
                                base_key = (league_id, season, player_outcome["position"])
                                totals["surplus"] -= replacement_totals.get(base_key, 0.0)
                                totals["starter"] -= season_baselines.get(base_key, {}).get("starter", 0.0)
                        player_outcome["outcomes"][str(horizon)] = {
                            key: round(value, 2) for key, value in totals.items()
                        }
                    outcomes.append(player_outcome)
    return outcomes
