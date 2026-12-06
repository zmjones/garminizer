"""Strava integration: OAuth2 connection and activity matching for external deep-links."""

from __future__ import annotations

import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from garminizer import models as m
from garminizer.api.deps import SessionDep
from garminizer.api.schemas import Model

router = APIRouter(prefix="/api/strava", tags=["strava"])

SETTING_KEY = "strava"
STRAVA_AUTH_URL = "https://www.strava.com/oauth/authorize"
STRAVA_TOKEN_URL = "https://www.strava.com/oauth/token"  # noqa: S105 - OAuth endpoint URL
STRAVA_API_BASE = "https://www.strava.com/api/v3"


class StravaStatus(Model):
    configured: bool
    connected: bool
    client_id: str | None
    athlete_name: str | None
    matched_count: int
    total_activities: int
    authorize_url: str | None
    callback_url: str


class StravaConfigIn(Model):
    client_id: str
    client_secret: str


class StravaSyncIn(Model):
    max_pages: int = 10
    sync_titles: bool = False
    sync_gear: bool = True


class StravaSyncResult(Model):
    fetched: int
    matched: int
    already_matched: int
    total_matched: int
    gear_synced: int = 0
    gear_links: int = 0


def _load(session: Session) -> dict[str, Any]:
    row = session.get(m.AppSetting, SETTING_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def _save(session: Session, data: dict[str, Any]) -> None:
    row = session.get(m.AppSetting, SETTING_KEY)
    if row is None:
        session.add(m.AppSetting(key=SETTING_KEY, value=data))
    else:
        row.value = dict(data)
    session.commit()


def _callback_url(request: Request) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/strava/callback"


def _authorize_url(cfg: dict[str, Any], callback: str) -> str | None:
    cid = str(cfg.get("client_id") or "").strip()
    state = str(cfg.get("oauth_state") or "").strip()
    if not cid or not state:
        return None
    params = urllib.parse.urlencode(
        {
            "client_id": cid,
            "redirect_uri": callback,
            "response_type": "code",
            "approval_prompt": "auto",
            "scope": "activity:read_all",
            "state": state,
        }
    )
    return f"{STRAVA_AUTH_URL}?{params}"


def _status(session: Session, request: Request, cfg: dict[str, Any]) -> StravaStatus:
    cb = _callback_url(request)
    configured = bool(cfg.get("client_id") and cfg.get("client_secret"))
    connected = bool(configured and cfg.get("refresh_token"))
    matched = int(
        session.scalar(select(func.count()).where(m.Activity.strava_id.is_not(None))) or 0
    )
    total = int(session.scalar(select(func.count()).select_from(m.Activity)) or 0)
    return StravaStatus(
        configured=configured,
        connected=connected,
        client_id=str(cfg["client_id"]) if cfg.get("client_id") else None,
        athlete_name=str(cfg["athlete_name"]) if cfg.get("athlete_name") else None,
        matched_count=matched,
        total_activities=total,
        authorize_url=_authorize_url(cfg, cb) if configured else None,
        callback_url=cb,
    )


def _post_form(url: str, payload: dict[str, str]) -> dict[str, Any]:
    encoded = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310 - fixed HTTPS URL
        url, data=encoded, headers={"Content-Type": "application/x-www-form-urlencoded"}
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - fixed HTTPS URL
            data = json.loads(resp.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise HTTPException(status_code=502, detail="unexpected response from Strava")
            return data
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise HTTPException(status_code=502, detail=f"Strava API error {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise HTTPException(
            status_code=502, detail=f"Could not reach Strava: {exc.reason}"
        ) from exc


def _get_json(url: str, access_token: str) -> Any:
    req = urllib.request.Request(  # noqa: S310 - fixed HTTPS URL
        url, headers={"Authorization": f"Bearer {access_token}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - fixed HTTPS URL
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise HTTPException(status_code=502, detail=f"Strava API error {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise HTTPException(
            status_code=502, detail=f"Could not reach Strava: {exc.reason}"
        ) from exc


def _valid_access_token(session: Session, cfg: dict[str, Any]) -> str:
    if not cfg.get("client_id") or not cfg.get("client_secret") or not cfg.get("refresh_token"):
        raise HTTPException(status_code=400, detail="Strava is not connected")
    expires_at = int(cfg.get("expires_at") or 0)
    token = str(cfg.get("access_token") or "")
    if token and expires_at > int(time.time()) + 120:
        return token
    refreshed = _post_form(
        STRAVA_TOKEN_URL,
        {
            "client_id": str(cfg["client_id"]),
            "client_secret": str(cfg["client_secret"]),
            "grant_type": "refresh_token",
            "refresh_token": str(cfg["refresh_token"]),
        },
    )
    cfg["access_token"] = str(refreshed["access_token"])
    cfg["refresh_token"] = str(refreshed.get("refresh_token") or cfg["refresh_token"])
    cfg["expires_at"] = int(refreshed.get("expires_at") or 0)
    _save(session, cfg)
    return str(cfg["access_token"])


@router.get("/status", response_model=StravaStatus)
def strava_status(session: SessionDep, request: Request) -> StravaStatus:
    cfg = _load(session)
    if cfg.get("client_id") and cfg.get("client_secret") and not cfg.get("oauth_state"):
        cfg["oauth_state"] = secrets.token_urlsafe(24)
        _save(session, cfg)
    return _status(session, request, cfg)


@router.post("/config", response_model=StravaStatus)
def strava_config(body: StravaConfigIn, session: SessionDep, request: Request) -> StravaStatus:
    cid = body.client_id.strip()
    secret = body.client_secret.strip()
    if not cid or not secret:
        raise HTTPException(status_code=422, detail="client_id and client_secret are required")
    cfg = _load(session)
    cfg["client_id"] = cid
    cfg["client_secret"] = secret
    cfg["oauth_state"] = secrets.token_urlsafe(24)
    _save(session, cfg)
    return _status(session, request, cfg)


@router.get("/callback", include_in_schema=False)
def strava_callback(
    session: SessionDep,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    if error or not code or not state:
        return RedirectResponse(url="/sync?strava=error", status_code=302)
    cfg = _load(session)
    expected = str(cfg.get("oauth_state") or "")
    if not expected or not hmac.compare_digest(state, expected):
        raise HTTPException(status_code=403, detail="invalid Strava OAuth state")
    data = _post_form(
        STRAVA_TOKEN_URL,
        {
            "client_id": str(cfg["client_id"]),
            "client_secret": str(cfg["client_secret"]),
            "code": code,
            "grant_type": "authorization_code",
        },
    )
    raw_athlete = data.get("athlete")
    athlete: dict[str, Any] = raw_athlete if isinstance(raw_athlete, dict) else {}
    first_n = str(athlete.get("firstname") or "").strip()
    last_n = str(athlete.get("lastname") or "").strip()
    cfg["access_token"] = str(data["access_token"])
    cfg["refresh_token"] = str(data["refresh_token"])
    cfg["expires_at"] = int(data.get("expires_at") or 0)
    cfg["athlete_name"] = f"{first_n} {last_n}".strip() or None
    cfg.pop("oauth_state", None)
    _save(session, cfg)
    return RedirectResponse(url="/sync?strava=connected", status_code=302)


def _match_candidate(
    item: dict[str, Any],
    candidates: list[tuple[int, datetime, float | None, int | None]],
) -> tuple[int, int, str | None, int | None] | None:
    sid = item.get("id")
    raw_start = item.get("start_date")
    if not isinstance(sid, int) or not isinstance(raw_start, str):
        return None
    try:
        s_ts = datetime.fromisoformat(raw_start.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None
    s_dist = float(item.get("distance") or 0.0)
    s_name = str(item.get("name") or "").strip() or None
    best_aid: int | None = None
    best_dt = timedelta(seconds=91)
    existing_sid: int | None = None
    for aid, g_ts, g_dist, g_sid in candidates:
        dt = abs(g_ts - s_ts)
        if dt >= best_dt:
            continue
        if (
            s_dist > 500
            and g_dist
            and g_dist > 500
            and abs(s_dist - g_dist) / max(s_dist, g_dist) > 0.15
        ):
            continue
        best_dt = dt
        best_aid = aid
        existing_sid = g_sid
    return (best_aid, sid, s_name, existing_sid) if best_aid is not None else None


def _gear_type_from_strava(gear_id: str) -> str:
    if gear_id.startswith("b"):
        return "bike"
    if gear_id.startswith("g"):
        return "shoes"
    return "other"


def _sync_strava_gear(
    session: Session, token: str, pairs: list[tuple[int, str]]
) -> tuple[int, int]:
    """Fetch unique Strava gear details and upsert into garmin.gear + garmin.activity_gear."""
    if not pairs:
        return 0, 0
    unique_ids = sorted({gid for _, gid in pairs})
    gear_synced = 0
    for gid in unique_ids:
        uuid = f"strava:{gid}"
        gtype = _gear_type_from_strava(gid)
        display_name: str | None = gid
        make: str | None = None
        model: str | None = None
        status = "active"
        total_distance_m: float | None = None
        try:
            detail = _get_json(f"{STRAVA_API_BASE}/gear/{gid}", token)
            if isinstance(detail, dict):
                display_name = (
                    str(detail.get("name") or detail.get("nickname") or gid).strip() or gid
                )
                make = str(detail.get("brand_name") or "").strip() or None
                model = str(detail.get("model_name") or "").strip() or None
                status = "retired" if detail.get("retired") else "active"
                if detail.get("distance") is not None:
                    total_distance_m = float(detail["distance"])
        except HTTPException:
            pass
        stmt = (
            pg_insert(m.Gear)
            .values(
                uuid=uuid,
                gear_type=gtype,
                display_name=display_name,
                make=make,
                model=model,
                status=status,
                total_distance_m=total_distance_m,
            )
            .on_conflict_do_update(
                index_elements=[m.Gear.uuid],
                set_={
                    "gear_type": gtype,
                    "display_name": display_name,
                    "make": make,
                    "model": model,
                    "status": status,
                    "total_distance_m": total_distance_m,
                },
            )
        )
        session.execute(stmt)
        gear_synced += 1

    unique_links = sorted({(aid, f"strava:{gid}") for aid, gid in pairs})
    if unique_links:
        link_stmt = (
            pg_insert(m.ActivityGear)
            .values([{"activity_id": aid, "gear_uuid": guuid} for aid, guuid in unique_links])
            .on_conflict_do_nothing()
        )
        session.execute(link_stmt)

    for gid in unique_ids:
        uuid = f"strava:{gid}"
        cnt = int(session.scalar(select(func.count()).where(m.ActivityGear.gear_uuid == uuid)) or 0)
        session.execute(update(m.Gear).where(m.Gear.uuid == uuid).values(total_activities=cnt))
    return gear_synced, len(unique_links)


@router.post("/sync", response_model=StravaSyncResult)
def strava_sync(body: StravaSyncIn, session: SessionDep) -> StravaSyncResult:
    """Match Strava activities to Garmin activities by UTC start time and distance."""
    cfg = _load(session)
    token = _valid_access_token(session, cfg)
    max_pages = max(1, min(body.max_pages, 30))

    g_rows = session.execute(
        select(
            m.Activity.activity_id,
            m.Activity.start_time_utc,
            m.Activity.distance_m,
            m.Activity.strava_id,
        )
    ).all()
    candidates = [
        (int(aid), ts.astimezone(UTC), float(dist) if dist is not None else None, sid)
        for aid, ts, dist, sid in g_rows
    ]

    fetched = 0
    matched = 0
    already = 0
    gear_pairs: list[tuple[int, str]] = []
    for page in range(1, max_pages + 1):
        url = f"{STRAVA_API_BASE}/athlete/activities?per_page=200&page={page}"
        items = _get_json(url, token)
        if not isinstance(items, list) or not items:
            break
        fetched += len(items)
        for item in items:
            if not isinstance(item, dict):
                continue
            hit = _match_candidate(item, candidates)
            if hit is None:
                continue
            best_aid, sid, s_name, existing_sid = hit
            gid = item.get("gear_id")
            if body.sync_gear and isinstance(gid, str) and gid.strip():
                gear_pairs.append((best_aid, gid.strip()))
            raw_wt = item.get("workout_type")
            wt_val = int(raw_wt) if isinstance(raw_wt, int) else None
            if existing_sid == sid and not body.sync_titles and wt_val is None:
                already += 1
                continue
            vals: dict[str, Any] = {
                "strava_id": sid,
                "strava_name": s_name,
                "strava_workout_type": wt_val,
            }
            if body.sync_titles and s_name:
                vals["name"] = s_name
            session.execute(
                update(m.Activity).where(m.Activity.activity_id == best_aid).values(**vals)
            )
            matched += 1
        if len(items) < 200:
            break

    gear_synced, gear_links = (
        _sync_strava_gear(session, token, gear_pairs) if body.sync_gear else (0, 0)
    )
    session.commit()
    total_matched = int(
        session.scalar(select(func.count()).where(m.Activity.strava_id.is_not(None))) or 0
    )
    return StravaSyncResult(
        fetched=fetched,
        matched=matched,
        already_matched=already,
        total_matched=total_matched,
        gear_synced=gear_synced,
        gear_links=gear_links,
    )


@router.delete("/disconnect", response_model=StravaStatus)
def strava_disconnect(session: SessionDep, request: Request) -> StravaStatus:
    cfg = _load(session)
    for k in ("access_token", "refresh_token", "expires_at", "athlete_name", "oauth_state"):
        cfg.pop(k, None)
    _save(session, cfg)
    return _status(session, request, cfg)
