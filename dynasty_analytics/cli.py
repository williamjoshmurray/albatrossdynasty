"""Command-line entry points for local Sleeper data snapshots."""

import argparse
import json
import re
import sys

from .sleeper import (
    SleeperApiError,
    get_league_snapshot,
    get_player_map,
    get_user,
    get_user_leagues,
    save_json,
)
from .nflverse import NflverseDataError, build_weekly_surplus, sync_weekly_files
from .fantasycalc import FantasyCalcApiError, sync_market_values
from .comparison import ComparisonDataError, build_comparison_dashboard
from .acquisition import AcquisitionDataError, sync_acquisition_history


def safe_name(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value)).strip("._") or "league"


def main():
    parser = argparse.ArgumentParser(description="Discover or snapshot Sleeper dynasty leagues.")
    commands = parser.add_subparsers(dest="command", required=True)

    leagues = commands.add_parser("leagues", help="List a Sleeper user's leagues for a season")
    leagues.add_argument("--username", required=True, help="Sleeper username or numeric user ID")
    leagues.add_argument("--season", required=True, help="Season year, such as 2026")

    sync = commands.add_parser("sync", help="Save a local JSON snapshot for one league")
    sync.add_argument("--league-id", required=True, help="Sleeper league ID")

    sync_user = commands.add_parser("sync-user", help="Save every league for a user and season")
    sync_user.add_argument("--username", required=True, help="Sleeper username or numeric user ID")
    sync_user.add_argument("--season", required=True, help="Season year, such as 2026")

    commands.add_parser("sync-players", help="Refresh Sleeper's NFL player ID map")

    nflverse = commands.add_parser("sync-nflverse", help="Download weekly NFL player statistics")
    nflverse.add_argument("--start-season", type=int, default=2016)
    nflverse.add_argument("--end-season", type=int, default=2026)
    nflverse.add_argument("--refresh", action="store_true", help="Redownload existing seasons")

    build = commands.add_parser("build-surplus", help="Score player weeks for each league and estimate surplus")
    build.add_argument("--start-season", type=int, default=2016)
    build.add_argument("--end-season", type=int, default=2026)

    commands.add_parser("sync-fantasycalc", help="Cache market values for your synced dynasty league formats")
    commands.add_parser("build-comparison", help="Create the local player-market comparison dashboard")
    acquisitions = commands.add_parser("sync-acquisitions", help="Cache draft history for player acquisition labels")
    acquisitions.add_argument("--refresh", action="store_true", help="Redownload historical league drafts and picks")

    args = parser.parse_args()
    try:
        if args.command == "leagues":
            user = get_user(args.username)
            if not user:
                raise SleeperApiError("No Sleeper user found for {!r}".format(args.username))
            result = get_user_leagues(user["user_id"], args.season)
            print(json.dumps({"user": user, "season": args.season, "leagues": result}, indent=2))
            return 0

        if args.command == "sync-user":
            user = get_user(args.username)
            if not user:
                raise SleeperApiError("No Sleeper user found for {!r}".format(args.username))
            leagues_for_season = get_user_leagues(user["user_id"], args.season) or []
            index_path = save_json(
                {"user": user, "season": args.season, "leagues": leagues_for_season},
                "sleeper_user_{}_{}_leagues.json".format(safe_name(user["user_id"]), args.season),
            )
            print("Saved league index ({})".format(index_path))
            for item in leagues_for_season:
                league_id = item.get("league_id")
                if not league_id:
                    continue
                snapshot = get_league_snapshot(league_id)
                league = snapshot.get("league") or item
                filename = "sleeper_{}_{}.json".format(
                    safe_name(league.get("name", "league")), league_id
                )
                path = save_json(snapshot, filename)
                print("Saved {} ({})".format(league.get("name", league_id), path))
            return 0

        if args.command == "sync-players":
            player_map = get_player_map()
            path = save_json(player_map, "sleeper_players_nfl.json")
            print("Saved {} player records ({})".format(len(player_map), path))
            return 0

        if args.command == "sync-nflverse":
            files = sync_weekly_files(args.start_season, args.end_season, force=args.refresh)
            for path, downloaded in files:
                print("{} {}".format("Downloaded" if downloaded else "Cached", path))
            return 0

        if args.command == "build-surplus":
            weekly_path, surplus_path, baseline_path, season_path = build_weekly_surplus(
                args.start_season, args.end_season
            )
            print("Wrote weekly points ({})".format(weekly_path))
            print("Wrote weekly surplus ({})".format(surplus_path))
            print("Wrote replacement baselines ({})".format(baseline_path))
            print("Wrote season summaries ({})".format(season_path))
            print("Scoring scope: QB/RB/WR/TE; FLEX and SUPER_FLEX slots allocate across the league.")
            return 0

        if args.command == "sync-fantasycalc":
            path, formats_count, leagues_count = sync_market_values()
            print("Saved FantasyCalc market values for {} leagues across {} unique formats ({})".format(
                leagues_count, formats_count, path
            ))
            print("FantasyCalc values are stored separately from production surplus.")
            return 0

        if args.command == "build-comparison":
            path, row_count, market_available, period = build_comparison_dashboard()
            print("Wrote comparison dashboard ({}) with {} player/pick rows.".format(path, row_count))
            print("Production window: {}-{} complete seasons.".format(
                period["first_season"], period["latest_complete"]
            ))
            print("Current season data: {} through week {}.".format(
                period["current_season"], period["current_week"]
            ))
            print("FantasyCalc market values: {}.".format("available" if market_available else "pending first sync"))
            return 0

        if args.command == "sync-acquisitions":
            paths, draft_count, incomplete_count = sync_acquisition_history(refresh=args.refresh)
            print("Saved Sleeper acquisition history for {} leagues, including {} completed drafts.".format(
                len(paths), draft_count
            ))
            if incomplete_count:
                print("{} league histories are incomplete; unmatched rostered players will show as unknown, not FA.".format(
                    incomplete_count
                ))
            return 0

        snapshot = get_league_snapshot(args.league_id)
        league = snapshot.get("league") or {}
        filename = "sleeper_{}_{}.json".format(safe_name(league.get("name", "league")), args.league_id)
        path = save_json(snapshot, filename)
        print("Saved {} ({})".format(league.get("name", args.league_id), path))
        print("League settings, rosters, users, traded picks, and draft metadata captured.")
        return 0
    except (SleeperApiError, NflverseDataError, FantasyCalcApiError, ComparisonDataError,
            AcquisitionDataError, KeyError, ValueError) as exc:
        print("Error: {}".format(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
