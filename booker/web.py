from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as _dt
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .__main__ import build_scheduler, print_summary
from .book import RESULT_WAITLISTED, SUCCESS_RESULTS, BurstExecutor
from .config import Account, ConfigError, load_config
from .reservations import Reservation, ReservationStore, ReservationStoreError
from .scheduler import Scheduler, _parse_iso

WEBUI_DIR = Path(__file__).parent / "webui"

_TIME_RE = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_COURSES_CACHE_TTL_S = 45.0


@dataclass
class WebState:
    scheduler: Scheduler
    store: ReservationStore
    accounts: list[Account]
    wake_event: asyncio.Event | None = None
    cache: dict = field(default_factory=dict)
    # Cluster usernames allowed to access every account (operator view).
    # "*" means any authenticated cluster user. Parsed from the
    # MEDI_UI_OPERATORS env var in main().
    operators: set[str] = field(default_factory=set)

    @property
    def account_names(self) -> list[str]:
        return [a.name for a in self.accounts]


def parse_operators(value: str | None) -> set[str]:
    if not value:
        return set()
    return {part.strip().lower() for part in value.split(",") if part.strip()}


_IDENTITY_HEADERS = (
    "X-Forwarded-User",
    "X-Auth-Request-Preferred-Username",
    "X-Auth-Request-User",
    "X-Auth-Request-Email",
)


def request_identity(request: Request) -> str | None:
    """Cluster username forwarded by the oauth-proxy sidecar, if any.

    None means the request bypassed the proxy (local/port-forward direct
    to the app port) — unrestricted local mode, as before.
    """
    for header in _IDENTITY_HEADERS:
        value = request.headers.get(header)
        if value and value.strip():
            return value.strip()
    return None


class ReservationCreate(BaseModel):
    kind: str
    account: str
    event_type_id: str | None = None
    instance_id: str | None = None
    partition_date: int | str | None = None
    name: str = ""
    trainer: str = ""
    room: str = ""
    start_at: str | None = None
    opens_at: str | None = None
    weekday: int | None = None
    time: str | None = None
    priority: int = 1
    waitlist_if_full: bool = False
    created_by: str | None = None


def _normalize_partition(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        cleaned = value.strip().replace("-", "")
        try:
            return int(cleaned)
        except ValueError:
            return None
    return None


def _serialize_instance(inst) -> dict:
    return {
        "id": inst.id,
        "name": inst.name,
        "event_type_id": inst.event_type_id,
        "start_at": inst.start_date.isoformat() if inst.start_date else None,
        "partition_date": inst.partition_date,
        "trainer": inst.trainer,
        "room": inst.room or "",
        "available_places": inst.available_places,
        "max_participants": inst.max_participants,
        "has_layout": inst.has_layout,
        "booking_opens_on": (
            inst.booking_info.booking_opens_on.isoformat()
            if inst.booking_info.booking_opens_on
            else None
        ),
        "booking_user_status": inst.booking_info.booking_user_status,
        "is_participant": inst.is_participant,
        "is_in_waiting_list": bool(inst.waiting_list_position),
        "waiting_list_position": inst.waiting_list_position,
    }


def _outcome_status(result: str) -> str:
    if result in SUCCESS_RESULTS:
        return "booked"
    if result == RESULT_WAITLISTED:
        return "waitlisted"
    return "failed"


async def _book_now(state: WebState, account: str, instance_id: str, partition_date: int) -> str:
    auth = await asyncio.to_thread(state.scheduler.ensure_auth_client, account)
    executor = BurstExecutor(auth)
    result = await asyncio.to_thread(executor.book, instance_id, partition_date)
    if result in SUCCESS_RESULTS and state.scheduler.history is not None:
        history = state.scheduler.history

        def _record() -> None:
            history.add(account, partition_date, instance_id)
            history.save()

        await asyncio.to_thread(_record)
    return result


def build_app(state: WebState) -> FastAPI:
    app = FastAPI(title="medi-bucher")

    def allowed_accounts(identity: str | None) -> tuple[bool, list[str]]:
        """(is_operator, allowed account names) for a cluster identity.

        No identity (proxy bypassed, local port-forward) is unrestricted.
        Otherwise the username maps to the account of the same name
        (email local-part also matches), unless the user is an operator
        (MEDI_UI_OPERATORS, "*" = any authenticated cluster user).
        """
        names = state.account_names
        if identity is None:
            return True, list(names)
        uname = identity.strip().lower()
        local = uname.split("@")[0]
        ops = {o.lower() for o in state.operators}
        if "*" in ops or uname in ops or local in ops:
            return True, list(names)
        mapped = [n for n in names if n.lower() in (uname, local)]
        return False, mapped

    def require_account(name: str, identity: str | None = None) -> Account:
        for account in state.accounts:
            if account.name == name:
                _is_op, allowed = allowed_accounts(identity)
                if name not in allowed:
                    raise HTTPException(
                        status_code=403,
                        detail=f"user {identity!r} cannot access account {name!r}",
                    )
                return account
        raise HTTPException(status_code=400, detail=f"unknown account {name!r}")

    def default_account(identity: str | None) -> str | None:
        is_op, allowed = allowed_accounts(identity)
        if is_op or not allowed:
            return None
        return allowed[0]

    def set_wake() -> None:
        if state.wake_event is not None:
            state.wake_event.set()

    def aware_for_account(value: _dt.datetime, account: Account) -> _dt.datetime:
        if value.tzinfo is not None:
            return value
        return value.replace(tzinfo=ZoneInfo(account.timezone))

    @app.get("/api/status")
    async def status(request: Request):
        identity = request_identity(request)
        is_operator, allowed = allowed_accounts(identity)
        auth_all = {}
        if state.scheduler.auth_status is not None:
            auth_all = state.scheduler.auth_status.all()
        accounts = []
        for account in state.accounts:
            if account.name not in allowed:
                continue
            entry = auth_all.get(account.name) or {}
            accounts.append(
                {
                    "name": account.name,
                    "auth_status": entry.get("status", "unknown"),
                    "checked_at": entry.get("checked_at"),
                }
            )
        triggers = [
            b.trigger_at
            for b in state.scheduler.current_plan
            if b.status == "eligible"
        ]
        last = state.scheduler.last_discovery_at
        return {
            "accounts": accounts,
            "identity": {
                "user": identity,
                "operator": is_operator,
                "accounts": allowed,
            },
            "last_discovery_at": last.isoformat() if last else None,
            "next_burst_at": min(triggers).isoformat() if triggers else None,
        }

    @app.get("/api/courses")
    async def courses(
        request: Request,
        from_date: str | None = Query(None, alias="from"),
        to: str | None = Query(None, alias="to"),
        account: str | None = None,
    ):
        identity = request_identity(request)
        _is_op, allowed = allowed_accounts(identity)
        today = _dt.date.today()
        try:
            start = _dt.date.fromisoformat(from_date) if from_date else today
            end = _dt.date.fromisoformat(to) if to else start + _dt.timedelta(days=13)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"invalid date: {exc}") from exc
        if end < start or (end - start).days > 31:
            raise HTTPException(status_code=400, detail="invalid date range")
        if end == start:
            # ScheduleClient.fetch treats a zero-day span as empty; widen
            # a single-day request to a one-day window.
            end = start + _dt.timedelta(days=1)
        if account:
            require_account(account, identity)
        else:
            account = default_account(identity)
        cache_key = (account or "", start.isoformat(), end.isoformat())
        hit = state.cache.get(cache_key)
        if hit is not None and hit[0] > time.monotonic():
            return hit[1]
        try:
            instances = await asyncio.to_thread(
                state.scheduler.fetch_instances, start, end, account
            )
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"schedule fetch failed: {type(exc).__name__}: {exc}",
            ) from exc
        payload = {
            "accounts": allowed,
            "instances": [_serialize_instance(i) for i in instances],
        }
        state.cache[cache_key] = (time.monotonic() + _COURSES_CACHE_TTL_S, payload)
        return payload

    @app.get("/api/reservations")
    async def list_reservations(request: Request, account: str | None = None):
        identity = request_identity(request)
        if account:
            require_account(account, identity)
        else:
            account = default_account(identity)
        return {
            "reservations": [
                r.to_dict() for r in state.store.list(account=account)
            ]
        }

    @app.post("/api/reservations", status_code=201)
    async def create_reservation(payload: ReservationCreate, request: Request):
        identity = request_identity(request)
        account = require_account(payload.account, identity)
        kind = payload.kind
        if kind not in ("one_off", "series"):
            raise HTTPException(status_code=422, detail="kind must be one_off or series")
        partition = _normalize_partition(payload.partition_date)
        created_by = identity or payload.created_by or "web"
        res = Reservation(
            kind=kind,
            account=payload.account,
            event_type_id=payload.event_type_id or "",
            instance_id=payload.instance_id,
            partition_date=partition,
            name=payload.name or "",
            trainer=payload.trainer or "",
            room=payload.room or "",
            weekday=payload.weekday,
            time=payload.time or "",
            start_at=payload.start_at,
            opens_at=payload.opens_at,
            priority=payload.priority or 1,
            waitlist_if_full=payload.waitlist_if_full,
            created_by=created_by,
        )
        if kind == "one_off":
            if not res.event_type_id or not res.instance_id or partition is None:
                raise HTTPException(
                    status_code=422,
                    detail="one_off requires event_type_id, instance_id, partition_date",
                )
        else:
            if (
                not res.event_type_id
                or res.weekday is None
                or not 1 <= res.weekday <= 7
                or not _TIME_RE.fullmatch(res.time or "")
            ):
                raise HTTPException(
                    status_code=422,
                    detail="series requires event_type_id, weekday 1..7, time HH:MM",
                )
        try:
            state.store.add(res)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        set_wake()

        if kind == "one_off":
            opens = _parse_iso(payload.opens_at)
            if opens is not None:
                opens_aware = aware_for_account(opens, account)
                if opens_aware <= _dt.datetime.now(_dt.timezone.utc):
                    # Gate already open: book right away instead of arming
                    # a burst that would never be planned (opens <= now).
                    try:
                        result = await _book_now(
                            state, payload.account, res.instance_id, partition
                        )
                        detail = result
                    except Exception as exc:
                        result = f"Error: {type(exc).__name__}: {exc}"
                        detail = result
                    state.store.update_status(
                        res.id, _outcome_status(result), detail
                    )
                    res = state.store.get(res.id) or res
        return res.to_dict()

    @app.post("/api/reservations/{reservation_id}/cancel")
    async def cancel_reservation(reservation_id: str, request: Request):
        existing = state.store.get(reservation_id)
        if existing is not None:
            require_account(existing.account, request_identity(request))
        try:
            res = state.store.cancel(reservation_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if res is None:
            raise HTTPException(status_code=404, detail="reservation not found")
        set_wake()
        return res.to_dict()

    # Static frontend last: API routes above take precedence.
    app.mount("/", StaticFiles(directory=str(WEBUI_DIR), html=True), name="webui")
    return app


async def _serve(state: WebState, host: str, port: int) -> None:
    state.wake_event = asyncio.Event()
    state.scheduler.wake_event = state.wake_event
    app = build_app(state)
    server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=port, log_level="warning")
    )
    daemon = asyncio.ensure_future(state.scheduler.run_daemon())
    try:
        await server.serve()
    finally:
        daemon.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await daemon
        state.scheduler.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="booker-web",
        description="medi-bucher web UI + booking daemon (single process).",
    )
    parser.add_argument(
        "config", nargs="?", default="config.yaml",
        help="path to config.yaml (default: config.yaml)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1; put oauth-proxy in front in-cluster)")
    parser.add_argument("--port", type=int, default=8080, help="bind port (default: 8080)")
    parser.add_argument("--reservations", default="reservations.json", help="path to reservations.json (default: reservations.json)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    for account in cfg.accounts:
        if not account.available:
            print(
                f"warning: account {account.name}: no credentials in config; "
                f"account will be skipped",
                file=sys.stderr,
            )
    print_summary(cfg)

    accounts = [a for a in cfg.accounts if a.available]
    if not accounts:
        print("booker-web: no available accounts (no credentials); nothing to schedule")
        return 0

    try:
        scheduler = build_scheduler(cfg, accounts, reservations_path=args.reservations)
    except ReservationStoreError as exc:
        print(f"booker-web: reservations file error: {exc}", file=sys.stderr)
        return 2
    state = WebState(
        scheduler=scheduler,
        store=scheduler.reservation_store,
        accounts=accounts,
        operators=parse_operators(os.environ.get("MEDI_UI_OPERATORS")),
    )
    try:
        asyncio.run(_serve(state, args.host, args.port))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
