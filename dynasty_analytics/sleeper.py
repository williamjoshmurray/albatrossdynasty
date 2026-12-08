"""Minimal read-only client for Sleeper's documented public API."""

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


API_ROOT = "https://api.sleeper.app/v1"


class SleeperApiError(RuntimeError):
    """Raised when Sleeper cannot return a usable API response."""


def get_json(path):
    url = API_ROOT + path
    request = Request(url, headers={"User-Agent": "dynasty-analytics-local/0.1"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise SleeperApiError("Sleeper returned HTTP {} for {}".format(exc.code, path))
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise SleeperApiError("Could not read Sleeper response for {}: {}".format(path, exc))


def get_user(username_or_id):
    return get_json("/user/{}".format(quote(str(username_or_id), safe="")))


def get_user_leagues(user_id, season, sport="nfl"):
    return get_json("/user/{}/leagues/{}/{}".format(quote(str(user_id), safe=""), sport, season))


def get_league_snapshot(league_id):
    league_id = quote(str(league_id), safe="")
    return {
        "league": get_json("/league/{}".format(league_id)),
        "rosters": get_json("/league/{}/rosters".format(league_id)),
        "users": get_json("/league/{}/users".format(league_id)),
        "traded_picks": get_json("/league/{}/traded_picks".format(league_id)),
        "drafts": get_json("/league/{}/drafts".format(league_id)),
    }


def get_player_map():
    """Return Sleeper's NFL player ID map; cache and refresh at most daily."""
    return get_json("/players/nfl")


def save_json(payload, filename):
    data_dir = Path(os.environ.get("DYNASTY_DATA_DIR", "data/raw"))
    data_dir.mkdir(parents=True, exist_ok=True)
    destination = data_dir / filename
    destination.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return destination
