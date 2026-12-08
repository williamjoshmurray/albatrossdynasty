"""Sync historical Sleeper draft picks to identify each player's league entry."""

import json
import os
from pathlib import Path
from urllib.parse import quote

from .nflverse import load_league_snapshots
from .sleeper import SleeperApiError, get_json


class AcquisitionDataError(RuntimeError):
    """Raised when Sleeper acquisition history cannot be read or cached."""


def _data_root():
    return Path(os.environ.get("DYNASTY_DATA_DIR", "data/raw"))


def _history_path(root, league_id):
    return root / "sleeper_acquisitions_{}.json".format(league_id)


def _fetch_history(root_league_id):
    history = []
    visited = set()
    league_id = str(root_league_id)
    complete = True
    while league_id and league_id not in visited:
        visited.add(league_id)
        try:
            league = get_json("/league/{}".format(quote(league_id, safe="")))
            drafts = get_json("/league/{}/drafts".format(quote(league_id, safe=""))) or []
        except SleeperApiError:
            complete = False
            break

        draft_rows = []
        for draft in drafts:
            if draft.get("status") != "complete" or not draft.get("draft_id"):
                continue
            draft_id = str(draft["draft_id"])
            try:
                picks = get_json("/draft/{}/picks".format(quote(draft_id, safe=""))) or []
            except SleeperApiError:
                complete = False
                continue
            draft_rows.append({"draft": draft, "picks": picks})

        history.append({
            "league_id": league_id,
            "season": str(league.get("season", "")),
            "previous_league_id": league.get("previous_league_id"),
            "drafts": draft_rows,
        })
        previous_league_id = league.get("previous_league_id")
        league_id = "" if previous_league_id in (None, "", 0, "0") else str(previous_league_id)

    if league_id in visited:
        complete = False
    history.sort(key=lambda item: (item.get("season", ""), item["league_id"]))
    all_drafts = [draft for item in history for draft in item["drafts"]]
    all_drafts.sort(key=lambda item: (
        int(item["draft"].get("season") or 0),
        int(item["draft"].get("start_time") or item["draft"].get("created") or 0),
    ))
    if all_drafts:
        all_drafts[0]["draft_kind"] = "startup"
        for entry in all_drafts[1:]:
            entry["draft_kind"] = "rookie"
    for league in history:
        league["drafts"].sort(key=lambda item: (
            int(item["draft"].get("season") or 0),
            int(item["draft"].get("start_time") or item["draft"].get("created") or 0),
        ))
        for entry in league["drafts"]:
            entry["draft_kind"] = next(
                item["draft_kind"] for item in all_drafts
                if item["draft"].get("draft_id") == entry["draft"].get("draft_id")
            )
    return {"root_league_id": str(root_league_id), "history_complete": complete, "leagues": history}


def sync_acquisition_history(raw_path=None, refresh=False):
    """Cache startup/rookie draft picks for each current synced league and its lineage."""
    root = Path(raw_path) if raw_path else _data_root()
    snapshots = load_league_snapshots(root)
    if not snapshots:
        raise AcquisitionDataError("No Sleeper league snapshots found in {}".format(root))

    written = []
    draft_count = 0
    incomplete_count = 0
    for snapshot in snapshots:
        league_id = str(snapshot["league"]["league_id"])
        destination = _history_path(root, league_id)
        if destination.exists() and not refresh:
            payload = json.loads(destination.read_text(encoding="utf-8"))
        else:
            payload = _fetch_history(league_id)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        draft_count += sum(len(item.get("drafts", [])) for item in payload.get("leagues", []))
        if not payload.get("history_complete", False):
            incomplete_count += 1
        written.append(destination)
    return written, draft_count, incomplete_count
