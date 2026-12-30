from __future__ import annotations

import asyncio
import datetime as _dt
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from .book import RESULT_NOT_OPEN, BurstExecutor, SUCCESS_RESULTS
from .client import AuthClient, ScheduleClient, ScheduleInstance
from .discovery import ResolvedTarget, Target, resolve_targets
from .reservations import Reservation, ReservationStore
from .state import AuthStatus, BookedHistory

DEFAULT_DISCOVERY_CADENCE_S = 6 * 3600
DEFAULT_HORIZON_DAYS = 14
# The Book POST must never be sent before bookingOpensOn: the server
# hard-rejects earlier attempts with 400 "Booking has not opened, yet."
# Preparation (fresh login, verification) happens at the pre-verify window,
# not by firing early. A small retry budget for NotOpen (below) absorbs
# loop jitter / clock skew around the gate.
DEFAULT_BURST_LEAD_S = 0
DEFAULT_NOT_OPEN_RETRIES = 2
DEFAULT_NOT_OPEN_DELAY_S = 1.0
DEFAULT_PREVERIFY_WINDOW_S = 10 * 60

STATUS_ELIGIBLE = "eligible"
STATUS_SKIP_AUTH = "skip_auth_failed"
STATUS_SKIP_INSTANCE_GONE = "skip_instance_gone"
STATUS_SKIP_OPENS_SHIFTED = "skip_opens_shifted"
STATUS_SKIP_ALREADY_BOOKED = "skip_already_booked"
STATUS_SKIP_SCHEDULE_CHANGE = "skip_schedule_change"
STATUS_SKIP_HISTORY = "skip_booked_history"

_BOOKED_USER_STATUSES = ("Booked",)


@dataclass
class PlannedBurst:
    account_name: str
    target: Target
    instance_id: str
    partition_date: int
    trigger_at: _dt.datetime
    fire_toward: _dt.datetime
    status: str = STATUS_ELIGIBLE
    reason: str = ""
    auth_status: str = "unknown"
    reservation_id: str | None = None
    kind: str = ""
    reservation: Reservation | None = None


def _utc_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc)


def _to_tz(dt: _dt.datetime | None, tz: ZoneInfo) -> _dt.datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _applies_tz(dt: _dt.datetime | None, tz: ZoneInfo) -> _dt.datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt


def _same_instant(a: _dt.datetime | None, b: _dt.datetime | None) -> bool:
    if a is None or b is None:
        return a is b
    return _to_tz(a, ZoneInfo("UTC")) == _to_tz(b, ZoneInfo("UTC"))


def _weekday(inst: ScheduleInstance, tz: ZoneInfo) -> int:
    return _applies_tz(inst.start_date, tz).isoweekday()


def _time_str(inst: ScheduleInstance, tz: ZoneInfo) -> str:
    return _applies_tz(inst.start_date, tz).strftime("%H:%M")


def _describe_start(inst: ScheduleInstance, tz: ZoneInfo) -> str:
    return f"W{_weekday(inst, tz)}@{_time_str(inst, tz)}"


def _parse_iso(value) -> _dt.datetime | None:
    if not value or not isinstance(value, str):
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return _dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def _target_for_reservation(res: Reservation, tz: ZoneInfo) -> Target:
    if res.kind == "series":
        return Target(
            name=res.name,
            day=res.weekday or 1,
            time=res.time or "00:00",
            priority=res.priority,
            event_type_id=res.event_type_id or None,
        )
    start = _parse_iso(res.start_at)
    if start is None:
        return Target(
            name=res.name,
            day=1,
            time="00:00",
            priority=res.priority,
            event_type_id=res.event_type_id or None,
        )
    local = _applies_tz(start, tz)
    return Target(
        name=res.name,
        day=local.isoweekday(),
        time=local.strftime("%H:%M"),
        priority=res.priority,
        event_type_id=res.event_type_id or None,
    )


def verify_burst(
    burst: PlannedBurst,
    instances: list[ScheduleInstance],
    tz: ZoneInfo | str = "UTC",
    history: BookedHistory | None = None,
) -> PlannedBurst:
    if isinstance(tz, str):
        tz = ZoneInfo(tz)

    burst.status = STATUS_ELIGIBLE
    burst.reason = ""

    resolved = resolve_targets(instances, [burst.target], tz)[0]
    day_inst = next(
        (i for i in resolved.instances if i.partition_date == burst.partition_date),
        None,
    )

    if day_inst is None:
        shifted = next(
            (
                i
                for i in instances
                if i.partition_date == burst.partition_date
                and i.name.lower() == burst.target.name.lower()
            ),
            None,
        )
        if shifted is not None:
            burst.status = STATUS_SKIP_SCHEDULE_CHANGE
            burst.reason = (
                f"schedule change: class now at {_describe_start(shifted, tz)} "
                f"(configured W{burst.target.day}@{burst.target.time})"
            )
        else:
            burst.status = STATUS_SKIP_INSTANCE_GONE
            burst.reason = "class instance no longer present in schedule data"
        return burst

    if day_inst.id != burst.instance_id:
        burst.status = STATUS_SKIP_INSTANCE_GONE
        burst.reason = f"classId changed {burst.instance_id} -> {day_inst.id}"
        return burst

    if history is not None and history.has(
        burst.account_name, burst.partition_date, burst.instance_id
    ):
        burst.status = STATUS_SKIP_HISTORY
        burst.reason = "already recorded in booked_history"
        return burst

    opens = day_inst.booking_info.booking_opens_on
    if not _same_instant(opens, burst.trigger_at):
        burst.status = STATUS_SKIP_OPENS_SHIFTED
        if opens is None:
            burst.reason = "bookingOpensOn no longer available"
        else:
            burst.reason = (
                f"bookingOpensOn changed: was {burst.trigger_at.isoformat()}, "
                f"now {opens.isoformat()}"
            )
        return burst

    bi = day_inst.booking_info
    if day_inst.is_participant or bi.booking_user_status in _BOOKED_USER_STATUSES:
        burst.status = STATUS_SKIP_ALREADY_BOOKED
        burst.reason = (
            f"already booked (booking_user_status={bi.booking_user_status!r}, "
            f"is_participant={day_inst.is_participant})"
        )
        return burst

    if _weekday(day_inst, tz) != burst.target.day or _time_str(day_inst, tz) != burst.target.time:
        burst.status = STATUS_SKIP_SCHEDULE_CHANGE
        burst.reason = (
            f"schedule change: actual {_describe_start(day_inst, tz)} != "
            f"configured W{burst.target.day}@{burst.target.time}"
        )
        return burst

    return burst


def verify_oneoff_burst(
    burst: PlannedBurst,
    instances: list[ScheduleInstance],
    tz: ZoneInfo | str = "UTC",
    history: BookedHistory | None = None,
) -> PlannedBurst:
    """Verify a one-off reservation against its reserved instance snapshot.

    Identity is (partition_date, instance_id, event_type_id) plus the
    reserved start/opens instants. Any drift means the class changed since
    the user armed it — skip and report, never follow to the new slot.
    """
    if isinstance(tz, str):
        tz = ZoneInfo(tz)

    burst.status = STATUS_ELIGIBLE
    burst.reason = ""

    res = burst.reservation
    if res is None:
        burst.status = STATUS_SKIP_INSTANCE_GONE
        burst.reason = "no reservation snapshot on burst"
        return burst

    same_day = [i for i in instances if i.partition_date == res.partition_date]
    day_inst = next(
        (
            i
            for i in same_day
            if i.id == res.instance_id and i.event_type_id == res.event_type_id
        ),
        None,
    )
    if day_inst is None:
        if same_day:
            burst.status = STATUS_SKIP_SCHEDULE_CHANGE
            burst.reason = (
                "reserved instance changed (classId/series differs from "
                "reservation); not following to the new slot"
            )
        else:
            burst.status = STATUS_SKIP_INSTANCE_GONE
            burst.reason = "reserved class instance no longer present in schedule data"
        return burst

    if history is not None and history.has(
        burst.account_name, burst.partition_date, burst.instance_id
    ):
        burst.status = STATUS_SKIP_HISTORY
        burst.reason = "already recorded in booked_history"
        return burst

    snap_opens = _parse_iso(res.opens_at)
    opens = day_inst.booking_info.booking_opens_on
    if snap_opens is not None and not _same_instant(opens, snap_opens):
        burst.status = STATUS_SKIP_OPENS_SHIFTED
        if opens is None:
            burst.reason = "bookingOpensOn no longer available"
        else:
            burst.reason = (
                f"bookingOpensOn changed: was {snap_opens.isoformat()}, "
                f"now {opens.isoformat()}"
            )
        return burst

    bi = day_inst.booking_info
    if day_inst.is_participant or bi.booking_user_status in _BOOKED_USER_STATUSES:
        burst.status = STATUS_SKIP_ALREADY_BOOKED
        burst.reason = (
            f"already booked (booking_user_status={bi.booking_user_status!r}, "
            f"is_participant={day_inst.is_participant})"
        )
        return burst

    snap_start = _parse_iso(res.start_at)
    if snap_start is not None:
        snap_local = _applies_tz(snap_start, tz)
        if (
            _weekday(day_inst, tz) != snap_local.isoweekday()
            or _time_str(day_inst, tz) != snap_local.strftime("%H:%M")
        ):
            burst.status = STATUS_SKIP_SCHEDULE_CHANGE
            burst.reason = (
                f"schedule change: actual {_describe_start(day_inst, tz)} != "
                f"reserved W{snap_local.isoweekday()}@{snap_local.strftime('%H:%M')}"
            )
        return burst

    return burst


def verify_bursts(
    plan: list[PlannedBurst],
    instances_by_account: dict[str, list[ScheduleInstance]],
    tz_by_account: dict[str, str] | None = None,
    history: BookedHistory | None = None,
) -> list[PlannedBurst]:
    for burst in plan:
        tz = (tz_by_account or {}).get(burst.account_name, "UTC")
        verify_burst(
            burst,
            instances_by_account.get(burst.account_name, []),
            tz,
            history,
        )
    return plan


def format_burst_line(burst: PlannedBurst) -> str:
    suffix = f" ({burst.reason})" if burst.reason else ""
    return (
        f"ACCOUNT={burst.account_name} TARGET={burst.target.name} "
        f"CLASSID={burst.instance_id} OPENS={burst.trigger_at.isoformat()} "
        f"START={burst.fire_toward.isoformat()} STATUS={burst.status} "
        f"AUTH={burst.auth_status}{suffix}"
    )


def format_verify_line(burst: PlannedBurst) -> str:
    if burst.status == STATUS_ELIGIBLE:
        return f"VERIFY {burst.instance_id} OK AUTH={burst.auth_status}"
    suffix = f" ({burst.reason})" if burst.reason else ""
    return (
        f"VERIFY {burst.instance_id} FAIL: {burst.status} "
        f"AUTH={burst.auth_status}{suffix}"
    )


async def _default_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def _default_on_burst(account_name: str, burst: PlannedBurst) -> None:
    await asyncio.sleep(0)
    print(f"BURST {account_name} {burst.instance_id} (dry: not bookable yet)")


class BurstFire:
    """on_burst glue: Book each due burst in parallel, persist successes."""

    def __init__(
        self,
        executor_factory,
        history: BookedHistory | None = None,
        *,
        dry_run: bool = False,
        not_open_retries: int = DEFAULT_NOT_OPEN_RETRIES,
        not_open_delay_s: float = DEFAULT_NOT_OPEN_DELAY_S,
        sleep_fn=_default_sleep,
        reservation_store: ReservationStore | None = None,
    ) -> None:
        self._executor_factory = executor_factory
        self._history = history
        self.dry_run = dry_run
        self._not_open_retries = not_open_retries
        self._not_open_delay_s = not_open_delay_s
        self._sleep = sleep_fn
        self._reservation_store = reservation_store
        self._executors: dict[str, BurstExecutor] = {}

    def _executor(self, account_name: str) -> BurstExecutor:
        if account_name not in self._executors:
            self._executors[account_name] = self._executor_factory(account_name)
        return self._executors[account_name]

    def close(self) -> None:
        self._executors.clear()

    @staticmethod
    def _outcome_status(result: str) -> str:
        if result in SUCCESS_RESULTS:
            return "booked"
        if result == "UserAddedToWaitingList":
            return "waitlisted"
        return "failed"

    def _record_outcome(
        self, burst: PlannedBurst, status: str, detail: str
    ) -> None:
        if self.dry_run or self._reservation_store is None or not burst.reservation_id:
            return
        try:
            if burst.kind == "series":
                self._reservation_store.record_occurrence(
                    burst.reservation_id,
                    {
                        "partition_date": burst.partition_date,
                        "instance_id": burst.instance_id,
                        "start_at": burst.fire_toward.isoformat(),
                        "opens_at": burst.trigger_at.isoformat(),
                        "status": status,
                        "detail": detail,
                    },
                )
            else:
                self._reservation_store.update_status(
                    burst.reservation_id, status, detail
                )
        except Exception as exc:
            print(
                f"warning: recording reservation outcome for "
                f"{burst.reservation_id} failed: {type(exc).__name__}: {exc}"
            )

    async def __call__(self, account_name: str, burst: PlannedBurst) -> None:
        try:
            executor = self._executor(account_name)
            result = await asyncio.to_thread(
                executor.book, burst.instance_id, burst.partition_date
            )
            # Only NotOpen is retried: it means the attempt still landed
            # before the server-side gate (loop jitter / clock skew), so a
            # short bounded retry at/after the gate can still win the spot.
            # Every other result is final, as before.
            retries = 0
            while result == RESULT_NOT_OPEN and retries < self._not_open_retries:
                retries += 1
                await self._sleep(self._not_open_delay_s)
                result = await asyncio.to_thread(
                    executor.book, burst.instance_id, burst.partition_date
                )
        except Exception as exc:
            # A failed Book (network, re-login, ...) must surface as an
            # outcome line, never crash the daemon loop mid-burst.
            detail = f"Error: {type(exc).__name__}: {exc}"
            self._record_outcome(burst, "failed", detail)
            print(f"burst: {account_name} {burst.instance_id} -> {detail}")
            return
        if result in SUCCESS_RESULTS:
            if self.dry_run:
                print(
                    "DRY-RUN: would record "
                    f"{account_name}::{burst.partition_date}::{burst.instance_id} "
                    "as booked"
                )
            elif self._history is not None:
                self._history.add(
                    account_name, burst.partition_date, burst.instance_id
                )
                self._history.save()
        self._record_outcome(burst, self._outcome_status(result), result)
        print(f"burst: {account_name} {burst.instance_id} -> {result}")


class Scheduler:
    def __init__(
        self,
        facility_id: str,
        account_names: list[str],
        account_tz: dict[str, str] | None = None,
        reservation_source=None,
        reservation_store: ReservationStore | None = None,
        wake_event: asyncio.Event | None = None,
        schedule_client_factory=None,
        auth_client_factory=None,
        now_fn=_utc_now,
        sleep_fn=_default_sleep,
        discovery_cadence_s: int = DEFAULT_DISCOVERY_CADENCE_S,
        horizon_days: int = DEFAULT_HORIZON_DAYS,
        burst_lead_s: int = DEFAULT_BURST_LEAD_S,
        preverify_window_s: int = DEFAULT_PREVERIFY_WINDOW_S,
        on_burst=None,
    ) -> None:
        self.facility_id = facility_id
        self.account_names = list(account_names)
        self.account_tz = dict(account_tz) if account_tz else {n: "UTC" for n in self.account_names}
        self._reservation_source = reservation_source or (lambda: [])
        self.reservation_store = reservation_store
        # When False (dry-run), skip/gone outcomes are never persisted.
        self.record_outcomes = True
        self.wake_event = wake_event
        self.now_fn = now_fn
        self.sleep_fn = sleep_fn if sleep_fn is not None else _default_sleep
        self.discovery_cadence_s = discovery_cadence_s
        self.horizon_days = horizon_days
        self.burst_lead_s = burst_lead_s
        self.preverify_window_s = preverify_window_s
        self.on_burst = on_burst if on_burst is not None else _default_on_burst

        self._schedule_factory = schedule_client_factory or _new_schedule_client
        self._auth_factory = auth_client_factory or _new_auth_client
        self._schedule_client: ScheduleClient | None = None
        self._auth_clients: dict[str, AuthClient] = {}
        self._suspended: set[str] = set()
        self._last_instances_by_account: dict[str, list[ScheduleInstance]] = {}
        self.history: BookedHistory | None = None
        self.auth_status: AuthStatus | None = None
        self.last_discovery_at: _dt.datetime | None = None
        self.current_plan: list[PlannedBurst] = []

    def auth_client(self, account_name: str) -> AuthClient | None:
        return self._auth_clients.get(account_name)

    def ensure_auth_client(self, account_name: str) -> AuthClient:
        """Return a logged-in client for the account, creating/logging in
        on first use (web reads/actions outside the daemon cadence)."""
        client = self._auth_clients.get(account_name)
        if client is None:
            client = self._auth_factory(account_name)
            self._auth_clients[account_name] = client
        if not getattr(client, "user_id", None):
            client.authenticate()
            self._record_auth(account_name, True, user_id=client.user_id)
        self._suspended.discard(account_name)
        return client

    def fetch_instances(
        self,
        from_date: _dt.date,
        to_date: _dt.date,
        account: str | None = None,
    ) -> list[ScheduleInstance]:
        auth = self.ensure_auth_client(account) if account else None
        return self._schedule().fetch(self.facility_id, from_date, to_date, auth=auth)

    def _auth_ok(self, account_name: str) -> bool:
        return (
            account_name in self._auth_clients
            and account_name not in self._suspended
        )

    def _record_auth(
        self, account_name: str, ok: bool, *, user_id: str | None = None
    ) -> None:
        if self.auth_status is not None:
            self.auth_status.set(account_name, ok, user_id=user_id)
            self.auth_status.save()

    def _drop_auth_client(self, account_name: str) -> None:
        client = self._auth_clients.pop(account_name, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def verify_auth(self, account_name: str) -> bool:
        """Refresh the account's session (fresh login + user-id resolve) so a
        queued burst fires on a known-good token; suspends on failure."""
        client = self._auth_clients.get(account_name)
        if client is None:
            self._record_auth(account_name, False)
            return False
        try:
            client.refresh()
        except Exception as exc:
            self._drop_auth_client(account_name)
            self._suspended.add(account_name)
            self._record_auth(account_name, False)
            print(
                f"error: account {account_name}: session refresh failed "
                f"({type(exc).__name__}); suspended"
            )
            return False
        self._record_auth(account_name, True, user_id=client.user_id)
        print(f"auth: account {account_name} status=ok user_id={client.user_id}")
        return True

    def plan(
        self,
        reservations: list[Reservation],
        instances: list[ScheduleInstance],
        now: _dt.datetime | None = None,
    ) -> list[PlannedBurst]:
        now = now or self.now_fn()
        candidates: list[tuple] = []
        for res in reservations:
            account_name = res.account
            if account_name not in self.account_names:
                continue
            tz_raw = self.account_tz.get(account_name, "UTC")
            tz = ZoneInfo(tz_raw) if isinstance(tz_raw, str) else tz_raw
            target = _target_for_reservation(res, tz)
            if res.kind == "series":
                resolved = resolve_targets(instances, [target], tz)[0]
                for inst in resolved.instances:
                    opens = inst.booking_info.booking_opens_on
                    if opens is None or opens <= now:
                        continue
                    candidates.append(
                        (
                            target.priority,
                            opens,
                            account_name,
                            target,
                            inst,
                            resolved.event_type_id,
                            res,
                        )
                    )
            elif res.kind == "one_off":
                inst = next(
                    (
                        i
                        for i in instances
                        if i.partition_date == res.partition_date
                        and i.id == res.instance_id
                        and i.event_type_id == res.event_type_id
                    ),
                    None,
                )
                if inst is None:
                    continue
                opens = inst.booking_info.booking_opens_on
                if opens is None or opens <= now:
                    continue
                candidates.append(
                    (
                        target.priority,
                        opens,
                        account_name,
                        target,
                        inst,
                        inst.event_type_id,
                        res,
                    )
                )
        candidates.sort(key=lambda c: (c[0], c[1]))

        seen_event: set[tuple] = set()
        seen_instance: set[tuple] = set()
        plan: list[PlannedBurst] = []
        for _priority, opens, account_name, target, inst, event_type_id, res in candidates:
            event_key = (account_name, inst.partition_date, event_type_id)
            instance_key = (account_name, inst.partition_date, inst.id)
            if event_key in seen_event or instance_key in seen_instance:
                continue
            seen_event.add(event_key)
            seen_instance.add(instance_key)
            plan.append(
                PlannedBurst(
                    account_name=account_name,
                    target=target,
                    instance_id=inst.id,
                    partition_date=inst.partition_date,
                    trigger_at=opens,
                    fire_toward=inst.start_date,
                    reservation_id=res.id,
                    kind=res.kind,
                    reservation=res,
                )
            )
        plan.sort(key=lambda b: b.trigger_at)
        return plan

    def _verify_planned(self, burst: PlannedBurst) -> None:
        instances = self._last_instances_by_account.get(burst.account_name, [])
        tz = self.account_tz.get(burst.account_name, "UTC")
        if burst.kind == "one_off":
            verify_oneoff_burst(burst, instances, tz, self.history)
        else:
            verify_burst(burst, instances, tz, self.history)

    def _store_outcome(
        self, reservation_id: str, kind: str, burst: PlannedBurst | None,
        status: str, detail: str,
    ) -> None:
        if not self.record_outcomes or self.reservation_store is None:
            return
        try:
            if kind == "series":
                occ = {"status": status, "detail": detail}
                if burst is not None:
                    occ.update(
                        {
                            "partition_date": burst.partition_date,
                            "instance_id": burst.instance_id,
                            "start_at": burst.fire_toward.isoformat(),
                            "opens_at": burst.trigger_at.isoformat(),
                        }
                    )
                self.reservation_store.record_occurrence(reservation_id, occ)
            else:
                self.reservation_store.update_status(reservation_id, status, detail)
        except Exception as exc:
            print(
                f"warning: recording reservation outcome for "
                f"{reservation_id} failed: {type(exc).__name__}: {exc}"
            )

    def _record_skip(self, burst: PlannedBurst) -> None:
        if not burst.reservation_id:
            return
        status = "failed" if burst.status == STATUS_SKIP_AUTH else "skipped"
        detail = f"{burst.status} {burst.reason}".strip()
        self._store_outcome(burst.reservation_id, burst.kind, burst, status, detail)

    async def authenticate_all(self) -> None:
        for name in self.account_names:
            client = self._auth_clients.get(name)
            if client is None:
                client = self._auth_factory(name)
                self._auth_clients[name] = client
            try:
                client.authenticate()
            except Exception as exc:
                self._drop_auth_client(name)
                self._suspended.add(name)
                self._record_auth(name, False)
                print(
                    f"error: account {name}: authentication failed "
                    f"({type(exc).__name__}), suspended until next discovery"
                )
                continue
            self._suspended.discard(name)
            self._record_auth(name, True, user_id=client.user_id)
            print(f"auth: account {name} status=ok user_id={client.user_id}")

    def _schedule(self) -> ScheduleClient:
        if self._schedule_client is None:
            self._schedule_client = self._schedule_factory()
        return self._schedule_client

    async def discovery_pass(self, verify: bool = True) -> list[PlannedBurst]:
        await self.authenticate_all()
        now = self.now_fn()
        from_date = now.date()
        to_date = from_date + _dt.timedelta(days=self.horizon_days)
        instances = self._schedule().fetch(self.facility_id, from_date, to_date)

        reservations = [
            r for r in self._reservation_source() if r.status == "armed"
        ]
        # One-offs whose reserved instance is inside the fetched horizon
        # but no longer exists there are gone for good: record the outcome
        # instead of leaving them armed forever. Beyond the horizon they
        # legitimately cannot be resolved yet, so leave them alone.
        horizon_to_int = int(to_date.strftime("%Y%m%d"))
        if self.record_outcomes and self.reservation_store is not None:
            for res in reservations:
                if (
                    res.kind != "one_off"
                    or not res.partition_date
                    or res.partition_date > horizon_to_int
                ):
                    continue
                found = any(
                    i.partition_date == res.partition_date
                    and i.id == res.instance_id
                    and i.event_type_id == res.event_type_id
                    for i in instances
                )
                if not found:
                    self._store_outcome(
                        res.id,
                        res.kind,
                        None,
                        "skipped",
                        "class instance no longer present in schedule",
                    )
        reservations = [
            r
            for r in reservations
            if r.status == "armed" and r.account not in self._suspended
        ]
        for name in self.account_names:
            if name in self._suspended:
                print(f"discovery: skipping account {name} (suspended)")
        self._last_instances_by_account = {
            name: instances
            for name in self.account_names
            if name not in self._suspended
        }

        plan = self.plan(reservations, instances, now=now)
        self.current_plan = plan
        self.last_discovery_at = now
        for burst in plan:
            burst.auth_status = (
                "ok" if self._auth_ok(burst.account_name) else "failed"
            )
        print(
            f"discovery: fetched {len(instances)} instances "
            f"({from_date}..{to_date}); {len(plan)} burst(s) scheduled"
        )
        if verify:
            for burst in plan:
                self._verify_planned(burst)
                print(format_verify_line(burst))
        return plan

    async def run_daemon(self) -> None:
        await self.authenticate_all()
        next_discovery_at = self.now_fn()
        plan: list[PlannedBurst] = []
        fired: set[int] = set()
        verified: set[int] = set()
        try:
            while True:
                now = self.now_fn()
                if now >= next_discovery_at:
                    plan = await self.discovery_pass(verify=False)
                    fired = set()
                    verified = set()
                    next_discovery_at = now + _dt.timedelta(seconds=self.discovery_cadence_s)

                for burst in plan:
                    if burst.status != STATUS_ELIGIBLE or id(burst) in verified:
                        continue
                    if now >= burst.trigger_at - _dt.timedelta(seconds=self.preverify_window_s):
                        self._verify_planned(burst)
                        if burst.status == STATUS_ELIGIBLE:
                            if self.verify_auth(burst.account_name):
                                burst.auth_status = "ok"
                            else:
                                burst.auth_status = "failed"
                                burst.status = STATUS_SKIP_AUTH
                                burst.reason = (
                                    "account session refresh failed; "
                                    "burst cancelled"
                                )
                        verified.add(id(burst))
                        print(format_verify_line(burst))
                        if burst.status != STATUS_ELIGIBLE:
                            self._record_skip(burst)

                due: list[PlannedBurst] = []
                for burst in plan:
                    if burst.status != STATUS_ELIGIBLE or id(burst) in fired:
                        continue
                    if now >= burst.trigger_at - _dt.timedelta(seconds=self.burst_lead_s):
                        due.append(burst)
                if due:
                    await asyncio.gather(*(self.on_burst(b.account_name, b) for b in due))
                    for burst in due:
                        fired.add(id(burst))

                now = self.now_fn()
                wake_at = [next_discovery_at]
                for burst in plan:
                    if burst.status != STATUS_ELIGIBLE:
                        continue
                    if id(burst) not in verified:
                        wake_at.append(
                            burst.trigger_at - _dt.timedelta(seconds=self.preverify_window_s)
                        )
                    if id(burst) not in fired:
                        wake_at.append(
                            burst.trigger_at - _dt.timedelta(seconds=self.burst_lead_s)
                        )
                wake_at = min(wake_at)
                delay = (wake_at - now).total_seconds()
                if delay > 0:
                    if self.wake_event is None:
                        await self.sleep_fn(delay)
                    else:
                        # Sleep until the next scheduled moment, but wake
                        # immediately when a new reservation is armed via
                        # the web UI so it gets planned without waiting
                        # for the next discovery cadence. (Do not clear the
                        # event first: an arm that happened while we were
                        # awake must still trigger the immediate re-plan.)
                        sleep_task = asyncio.ensure_future(self.sleep_fn(delay))
                        wake_task = asyncio.ensure_future(self.wake_event.wait())
                        await asyncio.wait(
                            {sleep_task, wake_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for task in (sleep_task, wake_task):
                            task.cancel()
                        await asyncio.gather(
                            sleep_task, wake_task, return_exceptions=True
                        )
                        if self.wake_event.is_set():
                            self.wake_event.clear()
                            next_discovery_at = self.now_fn()
        except asyncio.CancelledError:
            self.close()
            raise

    def close(self) -> None:
        if self._schedule_client is not None:
            try:
                self._schedule_client.close()
            except Exception:
                pass
            self._schedule_client = None
        for name, client in list(self._auth_clients.items()):
            try:
                client.close()
            except Exception:
                pass
        self._auth_clients.clear()


def _new_schedule_client() -> ScheduleClient:
    return ScheduleClient()


def _new_auth_client(account_name: str) -> AuthClient:
    return AuthClient(account_name)