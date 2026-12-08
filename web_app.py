"""Private-beta web entry point for the Dynasty Analytics pipeline."""

import base64
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from dynasty_analytics.acquisition import sync_acquisition_history
from dynasty_analytics.comparison import build_comparison_dashboard
from dynasty_analytics.fantasycalc import sync_market_values
from dynasty_analytics.nflverse import build_weekly_surplus, sync_weekly_files
from dynasty_analytics.sleeper import SleeperApiError, get_league_snapshot, get_player_map, get_user, get_user_leagues


logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("dynasty_analytics.web")
app = Flask(__name__, static_folder="web", static_url_path="/assets")
ROOT = Path(__file__).resolve().parent
STORAGE_ROOT = Path(os.environ.get("DYNASTY_STORAGE_ROOT", str(ROOT / ".local_data")))
USERS_ROOT = STORAGE_ROOT / "users"
SHARED_NFLVERSE = STORAGE_ROOT / "shared" / "nflverse"
MARKET_CACHE = STORAGE_ROOT / "shared" / "market-cache"
JOBS_ROOT = STORAGE_ROOT / "jobs"
CURRENT_SEASON = datetime.now(timezone.utc).year
PIPELINE_LOCK = threading.RLock()
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dynasty-build")


def _principal():
    """Return an allowlisted App Service Easy Auth principal, or None."""
    encoded = request.headers.get("X-MS-CLIENT-PRINCIPAL", "")
    if not encoded:
        return None
    try:
        payload = json.loads(base64.b64decode(encoded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return None

    claims = {}
    for claim in payload.get("claims", []):
        kind = str(claim.get("typ", "")).lower()
        value = str(claim.get("val", ""))
        if kind and value:
            claims.setdefault(kind, value)

    email = next((claims[key] for key in (
        "preferred_username", "email", "upn",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
    ) if claims.get(key)), "").lower()
    tenant = (claims.get("tid") or claims.get("http://schemas.microsoft.com/identity/claims/tenantid") or "").lower()
    object_id = claims.get("oid") or claims.get("http://schemas.microsoft.com/identity/claims/objectidentifier") or payload.get("userId") or email
    allowed_emails = {
        value.strip().lower()
        for value in os.environ.get("BETA_ALLOWED_EMAILS", "").split(",")
        if value.strip()
    }
    allowed_tenant = os.environ.get("BETA_ALLOWED_TENANT_ID", "").strip().lower()
    if not email or not object_id or email not in allowed_emails:
        return None
    if allowed_tenant and tenant != allowed_tenant:
        return None
    owner_key = hashlib.sha256(str(object_id).encode("utf-8")).hexdigest()[:32]
    return {"email": email, "owner_key": owner_key}


@app.before_request
def require_beta_identity():
    if request.path == "/healthz":
        return None
    if _principal() is None:
        return ("Sign-in required or this account is not on the private-beta allowlist.", 403)
    return None


def _safe_league_id(value):
    value = str(value or "")
    if not re.fullmatch(r"[0-9]{1,25}", value):
        raise ValueError("Choose a valid Sleeper league.")
    return value


def _user_folder(owner_key):
    return USERS_ROOT / owner_key


def _workspace(owner_key, league_id):
    return _user_folder(owner_key) / _safe_league_id(league_id)


def _raw_dir(workspace):
    return workspace / "raw"


def _processed_dir(workspace):
    return workspace / "processed"


def _manifest_path(workspace):
    return workspace / "active.json"


def _atomic_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
    temporary.replace(path)


def _job_path(job_id):
    if not re.fullmatch(r"[a-f0-9]{32}", str(job_id or "")):
        abort(404)
    return JOBS_ROOT / (job_id + ".json")


def _write_job(job_id, payload):
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    _atomic_json(_job_path(job_id), payload)


def _read_job(job_id, owner_key):
    path = _job_path(job_id)
    if not path.exists():
        abort(404)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("owner_key") != owner_key:
        abort(404)
    return payload


def _set_pipeline_environment(raw_path):
    os.environ["DYNASTY_DATA_DIR"] = str(raw_path)
    os.environ["DYNASTY_NFLVERSE_DIR"] = str(SHARED_NFLVERSE)
    os.environ["DYNASTY_MARKET_CACHE_DIR"] = str(MARKET_CACHE)


def _build_workspace(workspace, username, league_id, season, owner_key, job_id=None, refresh=False):
    raw_path = _raw_dir(workspace)
    processed_path = _processed_dir(workspace)
    raw_path.mkdir(parents=True, exist_ok=True)
    processed_path.mkdir(parents=True, exist_ok=True)
    SHARED_NFLVERSE.mkdir(parents=True, exist_ok=True)
    MARKET_CACHE.mkdir(parents=True, exist_ok=True)

    def stage(name, message):
        if job_id:
            _write_job(job_id, {
                "job_id": job_id,
                "owner_key": owner_key,
                "league_id": league_id,
                "status": "running",
                "stage": name,
                "message": message,
            })

    with PIPELINE_LOCK:
        try:
            _set_pipeline_environment(raw_path)
            if not refresh:
                stage("sleeper", "Refreshing the selected Sleeper league and player map.")
                user = get_user(username)
                if not user:
                    raise ValueError("Sleeper did not find that username.")
                selected = get_user_leagues(user["user_id"], str(season)) or []
                if not any(str(item.get("league_id")) == league_id for item in selected):
                    raise ValueError("That league is no longer listed for this Sleeper username and season.")
                snapshot = get_league_snapshot(league_id)
                snapshot["league"] = snapshot.get("league") or next(
                    item for item in selected if str(item.get("league_id")) == league_id
                )
                _atomic_json(raw_path / "sleeper_{}_{}.json".format(league_id, league_id), snapshot)
                player_map_path = raw_path / "sleeper_players_nfl.json"
                _atomic_json(player_map_path, get_player_map())
                _atomic_json(_manifest_path(workspace), {
                    "owner_key": owner_key,
                    "username": username,
                    "sleeper_user_id": str(user["user_id"]),
                    "league_id": league_id,
                    "league_name": snapshot["league"].get("name", league_id),
                    "season": str(season),
                    "created_at": datetime.now(timezone.utc).isoformat(),
                })
            else:
                stage("sleeper", "Refreshing current rosters and league settings.")
                user = get_user(username)
                if not user:
                    raise ValueError("Sleeper did not find that username.")
                selected = get_user_leagues(user["user_id"], str(season)) or []
                if not any(str(item.get("league_id")) == league_id for item in selected):
                    raise ValueError("The saved league is no longer available for this Sleeper user and season.")
                snapshot = get_league_snapshot(league_id)
                snapshot["league"] = snapshot.get("league") or next(
                    item for item in selected if str(item.get("league_id")) == league_id
                )
                _atomic_json(raw_path / "sleeper_{}_{}.json".format(league_id, league_id), snapshot)

            stage("production", "Loading weekly NFL production and building league scoring baselines.")
            sync_weekly_files(2016, CURRENT_SEASON, force=False)
            sync_weekly_files(CURRENT_SEASON, CURRENT_SEASON, force=True)
            build_weekly_surplus(
                2016,
                CURRENT_SEASON,
                raw_path=raw_path,
                output_path=processed_path,
                nflverse_path=SHARED_NFLVERSE,
            )

            stage("draft-history", "Loading the league's startup and rookie-draft history.")
            sync_acquisition_history(raw_path=raw_path)

            stage("market", "Refreshing the supported FantasyCalc market format.")
            market_path = processed_path / "fantasycalc_market_values.csv"
            sync_market_values(raw_path=raw_path, output_path=market_path)

            stage("dashboard", "Building your comparison dashboard.")
            dashboard_path = workspace / "player-market-comparison.html"
            build_comparison_dashboard(
                season_path=processed_path / "player_season_surplus.csv",
                market_path=market_path,
                output_path=dashboard_path,
                raw_path=raw_path,
            )
            if job_id:
                _write_job(job_id, {
                    "job_id": job_id,
                    "owner_key": owner_key,
                    "league_id": league_id,
                    "status": "complete",
                    "stage": "complete",
                    "message": "Your comparison dashboard is ready.",
                    "dashboard_url": "/api/dashboard/{}".format(job_id),
                    "league_name": json.loads(_manifest_path(workspace).read_text(encoding="utf-8"))["league_name"],
                })
        except Exception as exc:
            logger.exception("Data build failed for owner %s and league %s", owner_key, league_id)
            if job_id:
                _write_job(job_id, {
                    "job_id": job_id,
                    "owner_key": owner_key,
                    "league_id": league_id,
                    "status": "failed",
                    "stage": "failed",
                    "message": str(exc)[:400],
                })


def _refresh_market_data():
    """Refresh cached market values and dashboards every three hours."""
    for manifest_path in USERS_ROOT.glob("*/*/active.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            workspace = manifest_path.parent
            raw_path = _raw_dir(workspace)
            processed_path = _processed_dir(workspace)
            with PIPELINE_LOCK:
                _set_pipeline_environment(raw_path)
                market_path = processed_path / "fantasycalc_market_values.csv"
                sync_market_values(raw_path=raw_path, output_path=market_path)
                build_comparison_dashboard(
                    season_path=processed_path / "player_season_surplus.csv",
                    market_path=market_path,
                    output_path=workspace / "player-market-comparison.html",
                    raw_path=raw_path,
                )
        except Exception:
            logger.exception("Scheduled market refresh failed for %s", manifest_path)


def _refresh_production():
    """Refresh the latest nflverse season and rebuild all active league outputs."""
    try:
        with PIPELINE_LOCK:
            os.environ["DYNASTY_NFLVERSE_DIR"] = str(SHARED_NFLVERSE)
            sync_weekly_files(CURRENT_SEASON, CURRENT_SEASON, force=True)
    except Exception:
        logger.exception("Scheduled current-season stats refresh failed")
        return
    for manifest_path in USERS_ROOT.glob("*/*/active.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            _build_workspace(
                manifest_path.parent,
                manifest["username"],
                str(manifest["league_id"]),
                str(manifest["season"]),
                manifest["owner_key"],
                refresh=True,
            )
        except Exception:
            logger.exception("Scheduled production refresh failed for %s", manifest_path)


def _refresh_draft_history():
    """Refresh completed picks weekly so rookie outcomes can update after drafts."""
    for manifest_path in USERS_ROOT.glob("*/*/active.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            workspace = manifest_path.parent
            raw_path = _raw_dir(workspace)
            processed_path = _processed_dir(workspace)
            with PIPELINE_LOCK:
                _set_pipeline_environment(raw_path)
                sync_acquisition_history(raw_path=raw_path, refresh=True)
                build_comparison_dashboard(
                    season_path=processed_path / "player_season_surplus.csv",
                    market_path=processed_path / "fantasycalc_market_values.csv",
                    output_path=workspace / "player-market-comparison.html",
                    raw_path=raw_path,
                )
        except Exception:
            logger.exception("Scheduled draft-history refresh failed for %s", manifest_path)


def _start_scheduler():
    if os.environ.get("DYNASTY_DISABLE_SCHEDULER", "").lower() in {"1", "true", "yes"}:
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        logger.warning("APScheduler is not installed; scheduled refresh is disabled.")
        return
    scheduler = BackgroundScheduler(timezone="UTC", daemon=True)
    scheduler.add_job(
        _refresh_market_data,
        "interval",
        hours=3,
        id="fantasycalc-market-refresh",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        _refresh_production,
        "cron",
        hour=12,
        minute=30,
        id="nflverse-daily-refresh",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=7200,
    )
    scheduler.add_job(
        _refresh_draft_history,
        "cron",
        day_of_week="sun",
        hour=13,
        minute=0,
        id="sleeper-draft-history-refresh",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=7200,
    )
    scheduler.start()
    app.extensions["dynasty_refresh_scheduler"] = scheduler


@app.get("/")
def index():
    response = send_from_directory(ROOT / "web", "index.html", max_age=0)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.get("/healthz")
def healthz():
    return jsonify({"status": "ok"})


@app.get("/api/me")
def api_me():
    principal = _principal()
    if not principal:
        abort(403)
    return jsonify({"email": principal["email"], "season": CURRENT_SEASON})


@app.post("/api/leagues")
def api_leagues():
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip()
    season = str(body.get("season", CURRENT_SEASON)).strip()
    if not username or len(username) > 100 or not re.fullmatch(r"20[0-9]{2}", season):
        return jsonify({"error": "Enter a Sleeper username and a valid season."}), 400
    try:
        user = get_user(username)
        if not user:
            return jsonify({"error": "Sleeper did not find that username."}), 404
        leagues = get_user_leagues(user["user_id"], season) or []
    except SleeperApiError as exc:
        return jsonify({"error": str(exc)}), 502
    choices = [{
        "league_id": str(item.get("league_id", "")),
        "name": item.get("name") or "Unnamed league",
        "season": str(item.get("season") or season),
        "teams": item.get("total_rosters"),
        "status": item.get("status", ""),
        "sport": item.get("sport", "nfl"),
    } for item in leagues if item.get("league_id")]
    return jsonify({"username": user.get("username") or username, "season": season, "leagues": choices})


@app.post("/api/build")
def api_build():
    principal = _principal()
    body = request.get_json(silent=True) or {}
    username = str(body.get("username", "")).strip()
    season = str(body.get("season", CURRENT_SEASON)).strip()
    try:
        league_id = _safe_league_id(body.get("league_id"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if not username or len(username) > 100 or not re.fullmatch(r"20[0-9]{2}", season):
        return jsonify({"error": "Choose a Sleeper username, league, and valid season."}), 400

    job_id = uuid.uuid4().hex
    workspace = _workspace(principal["owner_key"], league_id)
    _write_job(job_id, {
        "job_id": job_id,
        "owner_key": principal["owner_key"],
        "league_id": league_id,
        "status": "queued",
        "stage": "queued",
        "message": "Your league analysis is queued.",
    })
    EXECUTOR.submit(_build_workspace, workspace, username, league_id, season, principal["owner_key"], job_id)
    return jsonify({"job_id": job_id, "status_url": "/api/jobs/{}".format(job_id)}), 202


@app.get("/api/jobs/<job_id>")
def api_job(job_id):
    principal = _principal()
    return jsonify(_read_job(job_id, principal["owner_key"]))


@app.get("/api/dashboard/<job_id>")
def api_dashboard(job_id):
    principal = _principal()
    job = _read_job(job_id, principal["owner_key"])
    if job.get("status") != "complete":
        abort(409)
    # The generated dashboard is kept in the user's private workspace. Resolve it from the
    # job record's validated, numeric league identifier rather than a caller-supplied path.
    league_id = str(job.get("league_id", ""))
    dashboard_path = _workspace(principal["owner_key"], league_id) / "player-market-comparison.html"
    if not dashboard_path.is_file():
        abort(404)
    return send_file(dashboard_path, mimetype="text/html", max_age=0)


def _install_scheduler():
    if not app.extensions.get("dynasty_refresh_scheduler"):
        _start_scheduler()


_install_scheduler()
