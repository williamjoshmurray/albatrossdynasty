"""Read and cache FantasyCalc's permitted current-values endpoint."""

import csv
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .nflverse import load_league_snapshots


API_URL = "https://api.fantasycalc.com/values/current"
CACHE_TTL = timedelta(hours=3)


class FantasyCalcApiError(RuntimeError):
    """Raised when the FantasyCalc current-values endpoint fails."""


def _data_root():
    return Path(os.environ.get("DYNASTY_DATA_DIR", "data/raw"))


def _league_query(league):
    roster_positions = league.get("roster_positions") or []
    qbs = roster_positions.count("QB") + roster_positions.count("SUPER_FLEX")
    if qbs < 1 or qbs > 2:
        raise FantasyCalcApiError(
            "FantasyCalc supports one or two QB slots; {} has {}".format(league.get("name"), qbs)
        )

    scoring = league.get("scoring_settings") or {}
    ppr = float(scoring.get("rec", 1.0) or 0.0)
    if ppr not in (0.0, 0.5, 1.0):
        raise FantasyCalcApiError(
            "FantasyCalc supports 0, 0.5, or 1 PPR; {} uses {}".format(league.get("name"), ppr)
        )

    te_bonus = float(scoring.get("bonus_rec_te", 0.0) or 0.0)
    if te_bonus <= 0:
        tep = "none"
    elif te_bonus <= 0.5:
        tep = "te+"
    else:
        tep = "te++"

    return {
        "isDynasty": "true",
        "numQbs": str(qbs),
        "numTeams": int(league.get("total_rosters") or 12),
        "ppr": ppr,
        "tep": tep,
    }


def _cache_path(query):
    tep = query["tep"].replace("+", "plus")
    key = "qbs{}_teams{}_ppr{}_{}".format(query["numQbs"], query["numTeams"], query["ppr"], tep)
    cache_root = Path(os.environ.get("DYNASTY_MARKET_CACHE_DIR", str(_data_root() / "market")))
    return cache_root / "fantasycalc_{}.json".format(key)


def _fresh_cache(cache_path, now):
    if not cache_path.exists():
        return None
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        fetched_at = datetime.fromisoformat(cached["fetched_at"].replace("Z", "+00:00"))
        if now - fetched_at < CACHE_TTL and isinstance(cached.get("results"), list):
            return cached
    except (KeyError, ValueError, json.JSONDecodeError):
        return None
    return None


def _fetch_current_values(query):
    request = Request(
        API_URL + "?" + urlencode(query),
        headers={"User-Agent": "dynasty-analytics-local/0.1"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise FantasyCalcApiError("FantasyCalc returned HTTP {}".format(exc.code))
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise FantasyCalcApiError("Could not read FantasyCalc response: {}".format(exc))
    if not isinstance(payload, list):
        raise FantasyCalcApiError("FantasyCalc returned an unexpected response shape")
    return payload


def _get_cached_values(query):
    cache_path = _cache_path(query)
    now = datetime.now(timezone.utc)
    cached = _fresh_cache(cache_path, now)
    if cached is not None:
        return cached

    results = _fetch_current_values(query)
    cached = {
        "source": "FantasyCalc",
        "fetched_at": now.isoformat().replace("+00:00", "Z"),
        "query": query,
        "results": results,
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cached, indent=2) + "\n", encoding="utf-8")
    return cached


def sync_market_values(raw_path=None, output_path=None):
    """Fetch/cache each unique league format and write normalized player/pick values."""
    raw_path = Path(raw_path) if raw_path else _data_root()
    output_path = Path(output_path) if output_path else Path("data/processed/fantasycalc_market_values.csv")
    snapshots = load_league_snapshots(raw_path)
    if not snapshots:
        raise FantasyCalcApiError("No Sleeper league snapshots found in {}".format(raw_path))

    formats = {}
    for snapshot in snapshots:
        league = snapshot["league"]
        query = _league_query(league)
        key = tuple(sorted(query.items()))
        formats.setdefault(key, {"query": query, "leagues": []})["leagues"].append(league)

    fields = ["snapshot_at", "source", "league_id", "league_name", "format_key", "asset_type",
              "asset_id", "asset_name", "position", "sleeper_id", "market_value", "overall_rank",
              "position_rank", "trend_30_day", "redraft_value", "is_starter"]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=fields)
        writer.writeheader()
        for format_key, bundle in formats.items():
            query = bundle["query"]
            cached = _get_cached_values(query)
            label = "{}QB-{}tm-{}ppr-{}tep".format(
                query["numQbs"], query["numTeams"], query["ppr"], query["tep"]
            )
            for league in bundle["leagues"]:
                for item in cached["results"]:
                    player = item.get("player") or {}
                    position = player.get("position", "")
                    writer.writerow({
                        "snapshot_at": cached["fetched_at"],
                        "source": "FantasyCalc",
                        "league_id": league.get("league_id", ""),
                        "league_name": league.get("name", ""),
                        "format_key": label,
                        "asset_type": "pick" if position == "PICK" else "player",
                        "asset_id": player.get("id", ""),
                        "asset_name": player.get("name", ""),
                        "position": position,
                        "sleeper_id": player.get("sleeperId", "") or "",
                        "market_value": item.get("value", ""),
                        "overall_rank": item.get("overallRank", ""),
                        "position_rank": item.get("positionRank", ""),
                        "trend_30_day": item.get("trend30Day", ""),
                        "redraft_value": item.get("redraftValue", ""),
                        "is_starter": item.get("starter", ""),
                    })
    return output_path, len(formats), sum(len(bundle["leagues"]) for bundle in formats.values())
