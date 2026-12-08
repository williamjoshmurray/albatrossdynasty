"""Download and normalize weekly player stats from nflverse releases."""

import csv
import gzip
import json
import os
import re
import statistics
from collections import defaultdict
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


NFLVERSE_STATS_URL = (
    "https://github.com/nflverse/nflverse-data/releases/download/"
    "stats_player/stats_player_week_{season}.csv.gz"
)
SKILL_POSITIONS = {"QB", "RB", "WR", "TE"}


class NflverseDataError(RuntimeError):
    """Raised when a weekly nflverse data file cannot be downloaded or read."""


def _data_root():
    return Path(os.environ.get("DYNASTY_DATA_DIR", "data/raw"))


def _nflverse_dir():
    return Path(os.environ.get("DYNASTY_NFLVERSE_DIR", str(_data_root() / "nflverse")))


def download_weekly_file(season, force=False):
    directory = _nflverse_dir()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "stats_player_week_{}.csv.gz".format(season)
    if destination.exists() and not force:
        return destination, False

    request = Request(
        NFLVERSE_STATS_URL.format(season=season),
        headers={"User-Agent": "dynasty-analytics-local/0.1"},
    )
    try:
        with urlopen(request, timeout=60) as response, destination.open("wb") as output:
            while True:
                chunk = response.read(1024 * 128)
                if not chunk:
                    break
                output.write(chunk)
    except HTTPError as exc:
        raise NflverseDataError("nflverse returned HTTP {} for season {}".format(exc.code, season))
    except (URLError, OSError, TimeoutError) as exc:
        if destination.exists():
            destination.unlink()
        raise NflverseDataError("Could not download nflverse season {}: {}".format(season, exc))
    return destination, True


def sync_weekly_files(start_season, end_season, force=False):
    if start_season > end_season:
        raise ValueError("start_season must be less than or equal to end_season")
    return [download_weekly_file(year, force=force) for year in range(start_season, end_season + 1)]


def load_sleeper_player_map(path):
    with open(path, "r", encoding="utf-8") as file_obj:
        players = json.load(file_obj)
    by_gsis = {}
    name_matches = defaultdict(dict)
    for player in players.values():
        gsis_id = player.get("gsis_id")
        if gsis_id and gsis_id not in {"NA", "0"}:
            by_gsis[gsis_id] = {
                "sleeper_id": str(player.get("player_id", "")),
                "sleeper_name": player.get("full_name", ""),
            }
        name = re.sub(r"[^a-z0-9]", "", (player.get("full_name") or "").lower())
        player_id = str(player.get("player_id", ""))
        if name and player_id and player.get("position"):
            key = "name:{}:{}".format(player.get("position"), name)
            name_matches[key][player_id] = player
    for key, players_by_id in name_matches.items():
        # Only use a name fallback when it identifies one Sleeper player at that position.
        if len(players_by_id) == 1:
            player_id, player = next(iter(players_by_id.items()))
            by_gsis[key] = {"sleeper_id": player_id, "sleeper_name": player.get("full_name", "")}
    return by_gsis


def load_league_snapshots(path):
    snapshots = []
    for filename in sorted(Path(path).glob("sleeper_*.json")):
        if filename.name.startswith("sleeper_user_") or filename.name == "sleeper_players_nfl.json":
            continue
        with filename.open("r", encoding="utf-8") as file_obj:
            snapshot = json.load(file_obj)
        league = snapshot.get("league")
        if league and league.get("league_id"):
            snapshots.append(snapshot)
    return snapshots


def _number(row, field):
    try:
        value = row.get(field, "")
        return float(value) if value not in (None, "", "NA", "NaN") else 0.0
    except (TypeError, ValueError):
        return 0.0


def score_skill_player(row, scoring):
    """Score QB/RB/WR/TE production under a Sleeper scoring_settings object."""
    position = row.get("position", "")
    points = 0.0
    components = (
        ("passing_yards", "pass_yd"),
        ("passing_tds", "pass_td"),
        ("passing_interceptions", "pass_int"),
        ("passing_2pt_conversions", "pass_2pt"),
        ("rushing_yards", "rush_yd"),
        ("rushing_tds", "rush_td"),
        ("rushing_2pt_conversions", "rush_2pt"),
        ("receiving_yards", "rec_yd"),
        ("receiving_tds", "rec_td"),
        ("receiving_2pt_conversions", "rec_2pt"),
        ("receptions", "rec"),
        ("fumbles_lost_total", "fum_lost"),
        ("special_teams_tds", "st_td"),
        ("fumble_recovery_own", "fum_rec"),
        ("fumble_recovery_opp", "fum_rec"),
        ("fumble_recovery_tds", "fum_rec_td"),
    )
    for stat_field, scoring_field in components:
        points += _number(row, stat_field) * float(scoring.get(scoring_field, 0.0) or 0.0)
    if position == "TE":
        points += _number(row, "receptions") * float(scoring.get("bonus_rec_te", 0.0) or 0.0)
    return points


def _league_slots(league):
    positions = league.get("roster_positions") or []
    teams = int(league.get("total_rosters") or 0)
    direct = {position: 0 for position in SKILL_POSITIONS}
    for position in positions:
        if position in direct:
            direct[position] += teams
    flex = positions.count("FLEX") * teams
    superflex = positions.count("SUPER_FLEX") * teams
    return direct, flex, superflex


def _replacement_thresholds(players, league):
    """Allocate league-wide starters in direct, FLEX, then SUPER_FLEX order."""
    direct, flex_slots, superflex_slots = _league_slots(league)
    candidates = sorted(players, key=lambda player: (-player["fantasy_points"], player["gsis_id"]))
    used = set()
    started = defaultdict(int)

    def fill(slot_count, positions):
        for _ in range(slot_count):
            choice = next(
                (player for player in candidates
                 if player["gsis_id"] not in used and player["position"] in positions),
                None,
            )
            if choice is None:
                break
            used.add(choice["gsis_id"])
            started[choice["position"]] += 1

    for position in ("QB", "RB", "WR", "TE"):
        fill(direct[position], {position})
    fill(flex_slots, {"RB", "WR", "TE"})
    fill(superflex_slots, SKILL_POSITIONS)

    by_position = defaultdict(list)
    for player in candidates:
        by_position[player["position"]].append(player["fantasy_points"])
    thresholds = {}
    for position in SKILL_POSITIONS:
        rank = started[position]
        values = by_position[position]
        thresholds[position] = values[rank] if rank < len(values) else 0.0
    # Benchmark against the dedicated positional starters (e.g. 20 WRs in a
    # 10-team league with two WR slots). FLEX/SUPER_FLEX remain in replacement.
    direct_starter_counts = {position: direct[position] for position in SKILL_POSITIONS}
    median_starter_points = {}
    for position in SKILL_POSITIONS:
        starter_scores = sorted(by_position[position], reverse=True)[:direct_starter_counts[position]]
        median_starter_points[position] = statistics.median(starter_scores) if starter_scores else None
    return thresholds, started, median_starter_points, direct_starter_counts


def _write_season_summary(surplus_path, output_path):
    totals = defaultdict(lambda: {
        "league_id": "", "league_name": "", "season": 0, "gsis_id": "", "sleeper_id": "", "player_name": "",
        "position": "", "teams": set(), "weeks_with_stats": 0, "season_points": 0.0,
        "replacement_points_sum": 0.0, "season_surplus": 0.0,
        "season_vs_median_starter": 0.0, "starter_metric_weeks": 0,
        "dedicated_starters_at_position": 0,
    })
    with surplus_path.open("r", newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            key = (row["league_id"], row["season"], row["gsis_id"])
            item = totals[key]
            item["league_name"] = row["league_name"]
            item["league_id"] = row["league_id"]
            item["season"] = int(row["season"])
            item["gsis_id"] = row["gsis_id"]
            item["sleeper_id"] = row["sleeper_id"]
            item["player_name"] = row["player_name"]
            item["position"] = row["position"]
            item["teams"].update(filter(None, row["team"].split("/")))
            item["weeks_with_stats"] += 1
            item["season_points"] += float(row["fantasy_points"])
            item["replacement_points_sum"] += float(row["replacement_points"])
            item["season_surplus"] += float(row["points_above_replacement"])
            item["dedicated_starters_at_position"] = int(
                row.get("dedicated_starters_at_position") or item["dedicated_starters_at_position"]
            )

    season_groups = defaultdict(list)
    for item in totals.values():
        season_groups[(item["league_id"], item["season"], item["position"])].append(item)
    for group in season_groups.values():
        starter_count = max((item["dedicated_starters_at_position"] for item in group), default=0)
        starter_season_points = sorted(
            (item["season_points"] for item in group), reverse=True
        )[:starter_count]
        median_starter_season_points = (
            statistics.median(starter_season_points) if starter_season_points else None
        )
        for item in group:
            if median_starter_season_points is not None:
                item["season_vs_median_starter"] = item["season_points"] - median_starter_season_points
                item["starter_metric_weeks"] = item["weeks_with_stats"]

    fields = ["league_id", "league_name", "season", "gsis_id", "sleeper_id", "player_name", "position",
              "teams", "weeks_with_stats", "season_points", "replacement_points_sum", "season_surplus",
              "surplus_per_stat_week", "season_vs_median_starter", "vs_median_starter_per_stat_week",
              "starter_metric_weeks"]
    with output_path.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=fields)
        writer.writeheader()
        for (league_id, _, _), item in sorted(totals.items()):
            weeks = item["weeks_with_stats"]
            writer.writerow({
                "league_id": league_id,
                "league_name": item["league_name"],
                "season": item["season"],
                "gsis_id": item["gsis_id"],
                "sleeper_id": item["sleeper_id"],
                "player_name": item["player_name"],
                "position": item["position"],
                "teams": "/".join(sorted(item["teams"])),
                "weeks_with_stats": weeks,
                "season_points": round(item["season_points"], 4),
                "replacement_points_sum": round(item["replacement_points_sum"], 4),
                "season_surplus": round(item["season_surplus"], 4),
                "surplus_per_stat_week": round(item["season_surplus"] / weeks, 4) if weeks else "",
                "season_vs_median_starter": round(item["season_vs_median_starter"], 4),
                "vs_median_starter_per_stat_week": round(
                    item["season_vs_median_starter"] / item["starter_metric_weeks"], 4
                ) if item["starter_metric_weeks"] else "",
                "starter_metric_weeks": item["starter_metric_weeks"],
            })


def build_weekly_surplus(start_season, end_season, raw_path=None, output_path=None, nflverse_path=None):
    """Create league-specific weekly points and points-above-replacement CSVs."""
    root = _data_root()
    raw_path = Path(raw_path) if raw_path else root
    output_path = Path(output_path) if output_path else Path("data/processed")
    nflverse_path = Path(nflverse_path) if nflverse_path else _nflverse_dir()
    player_map = load_sleeper_player_map(raw_path / "sleeper_players_nfl.json")
    snapshots = load_league_snapshots(raw_path)
    if not snapshots:
        raise NflverseDataError("No Sleeper league snapshots found in {}".format(raw_path))

    output_path.mkdir(parents=True, exist_ok=True)
    weekly_path = output_path / "player_week_points.csv"
    surplus_path = output_path / "player_week_surplus.csv"
    baseline_path = output_path / "replacement_baselines.csv"
    season_path = output_path / "player_season_surplus.csv"
    point_fields = ["league_id", "league_name", "season", "week", "gsis_id", "sleeper_id",
                    "player_name", "position", "team", "fantasy_points"]
    surplus_fields = point_fields + ["replacement_points", "points_above_replacement",
                                     "median_starter_points", "points_vs_median_starter",
                                     "startable_players_at_position", "dedicated_starters_at_position",
                                     "positional_starters", "replacement_rank"]

    baseline_fields = ["league_id", "league_name", "season", "week", "position",
                       "positional_starters", "dedicated_positional_starters",
                       "replacement_rank", "replacement_points"]

    with weekly_path.open("w", newline="", encoding="utf-8") as points_file, \
            surplus_path.open("w", newline="", encoding="utf-8") as surplus_file, \
            baseline_path.open("w", newline="", encoding="utf-8") as baseline_file:
        point_writer = csv.DictWriter(points_file, fieldnames=point_fields)
        surplus_writer = csv.DictWriter(surplus_file, fieldnames=surplus_fields)
        baseline_writer = csv.DictWriter(baseline_file, fieldnames=baseline_fields)
        point_writer.writeheader()
        surplus_writer.writeheader()
        baseline_writer.writeheader()

        for season in range(start_season, end_season + 1):
            stats_path = nflverse_path / "stats_player_week_{}.csv.gz".format(season)
            if not stats_path.exists():
                raise NflverseDataError("Missing {}; run sync-nflverse first".format(stats_path))

            by_week = defaultdict(dict)
            with gzip.open(str(stats_path), "rt", newline="", encoding="utf-8") as stats_file:
                for row in csv.DictReader(stats_file):
                    if row.get("season_type", "REG").upper() not in {"REG", "REGULAR"}:
                        continue
                    position = row.get("position")
                    if position not in SKILL_POSITIONS:
                        continue
                    gsis_id = row.get("player_id", "")
                    week = int(float(row.get("week") or 0))
                    if not gsis_id or week < 1:
                        continue
                    key = gsis_id
                    values = by_week[week].setdefault(key, {
                        "gsis_id": gsis_id,
                        "player_name": row.get("player_display_name") or row.get("player_name") or "",
                        "position": position,
                        "teams": set(),
                        "raw_rows": [],
                    })
                    values["teams"].add(row.get("team", ""))
                    values["raw_rows"].append(row)

            for week, week_players in sorted(by_week.items()):
                for snapshot in snapshots:
                    league = snapshot["league"]
                    scoring = league.get("scoring_settings") or {}
                    scored = []
                    for values in week_players.values():
                        points = sum(score_skill_player(row, scoring) for row in values["raw_rows"])
                        mapping = player_map.get(values["gsis_id"], {})
                        if not mapping:
                            normalized_name = re.sub(
                                r"[^a-z0-9]", "", (values["player_name"] or "").lower()
                            )
                            mapping = player_map.get(
                                "name:{}:{}".format(values["position"], normalized_name), {}
                            )
                        scored.append({
                            "league_id": str(league["league_id"]),
                            "league_name": league.get("name", ""),
                            "season": season,
                            "week": week,
                            "gsis_id": values["gsis_id"],
                            "sleeper_id": mapping.get("sleeper_id", ""),
                            "player_name": values["player_name"],
                            "position": values["position"],
                            "team": "/".join(sorted(team for team in values["teams"] if team)),
                            "fantasy_points": round(points, 4),
                        })

                    thresholds, started, median_starter_points, direct_starter_counts = _replacement_thresholds(scored, league)
                    for position in sorted(SKILL_POSITIONS):
                        baseline_writer.writerow({
                            "league_id": str(league["league_id"]),
                            "league_name": league.get("name", ""),
                            "season": season,
                            "week": week,
                            "position": position,
                            "positional_starters": started[position],
                            "dedicated_positional_starters": direct_starter_counts[position],
                            "replacement_rank": started[position] + 1,
                            "replacement_points": round(thresholds[position], 4),
                        })
                    for item in scored:
                        point_writer.writerow(item)
                        replacement = thresholds[item["position"]]
                        surplus_writer.writerow(dict(
                            item,
                            replacement_points=round(replacement, 4),
                            points_above_replacement=round(item["fantasy_points"] - replacement, 4),
                            median_starter_points=(
                                round(median_starter_points[item["position"]], 4)
                                if median_starter_points[item["position"]] is not None else ""
                            ),
                            points_vs_median_starter=(
                                round(item["fantasy_points"] - median_starter_points[item["position"]], 4)
                                if median_starter_points[item["position"]] is not None else ""
                            ),
                            dedicated_starters_at_position=direct_starter_counts[item["position"]],
                            startable_players_at_position=started[item["position"]],
                            positional_starters=started[item["position"]],
                            replacement_rank=started[item["position"]] + 1,
                        ))

    _write_season_summary(surplus_path, season_path)
    return weekly_path, surplus_path, baseline_path, season_path
