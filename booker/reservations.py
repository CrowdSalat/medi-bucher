from __future__ import annotations

import datetime as _dt
import json
import os
import threading
import uuid
from dataclasses import dataclass, field

from .state import _atomic_write

STATUSES = ("armed", "booked", "waitlisted", "failed", "skipped", "cancelled")

_TERMINAL = ("booked", "failed", "skipped", "cancelled")


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


@dataclass
class Reservation:
    id: str = ""
    kind: str = ""
    account: str = ""
    status: str = "armed"
    event_type_id: str = ""
    instance_id: str | None = None
    partition_date: int | None = None
    name: str = ""
    trainer: str = ""
    room: str = ""
    weekday: int | None = None
    time: str = ""
    start_at: str | None = None
    opens_at: str | None = None
    priority: int = 1
    waitlist_if_full: bool = False
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""
    events: list[dict] = field(default_factory=list)
    occurrences: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "account": self.account,
            "status": self.status,
            "event_type_id": self.event_type_id,
            "instance_id": self.instance_id,
            "partition_date": self.partition_date,
            "name": self.name,
            "trainer": self.trainer,
            "room": self.room,
            "weekday": self.weekday,
            "time": self.time,
            "start_at": self.start_at,
            "opens_at": self.opens_at,
            "priority": self.priority,
            "waitlist_if_full": self.waitlist_if_full,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "events": [
                dict(e) if isinstance(e, dict) else e for e in self.events
            ],
            "occurrences": [
                dict(o) if isinstance(o, dict) else o
                for o in self.occurrences
            ],
        }

    @classmethod
    def from_dict(cls, raw: dict) -> "Reservation":
        if not isinstance(raw, dict):
            raise ValueError("reservation must be a dict")

        def _str(key: str, default: str = "") -> str:
            val = raw.get(key, default)
            if val is None:
                return default
            return val if isinstance(val, str) else str(val)

        def _opt_str(key: str) -> str | None:
            val = raw.get(key)
            return val if isinstance(val, str) else None

        def _opt_int(key: str) -> int | None:
            val = raw.get(key)
            if isinstance(val, bool) or val is None:
                return None
            try:
                return int(val)
            except (TypeError, ValueError):
                return None

        def _list_of_dicts(key: str) -> list[dict]:
            val = raw.get(key)
            if not isinstance(val, list):
                return []
            return [dict(v) for v in val if isinstance(v, dict)]

        try:
            priority = int(raw.get("priority", 1) or 1)
        except (TypeError, ValueError):
            priority = 1

        return cls(
            id=_str("id"),
            kind=_str("kind"),
            account=_str("account"),
            status=_str("status", "armed") or "armed",
            event_type_id=_str("event_type_id"),
            instance_id=_opt_str("instance_id"),
            partition_date=_opt_int("partition_date"),
            name=_str("name"),
            trainer=_str("trainer"),
            room=_str("room"),
            weekday=_opt_int("weekday"),
            time=_str("time"),
            start_at=_opt_str("start_at"),
            opens_at=_opt_str("opens_at"),
            priority=priority,
            waitlist_if_full=bool(raw.get("waitlist_if_full", False)),
            created_by=_str("created_by"),
            created_at=_str("created_at"),
            updated_at=_str("updated_at"),
            events=_list_of_dicts("events"),
            occurrences=_list_of_dicts("occurrences"),
        )


class ReservationStoreError(ValueError):
    pass


class ReservationStore:
    """Single-process store persisted as one JSON file (version 1)."""

    def __init__(self, path: str = "reservations.json") -> None:
        self.path = path
        self._lock = threading.RLock()
        self._reservations: dict[str, Reservation] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not os.path.exists(self.path):
                return
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError) as exc:
                raise ReservationStoreError(
                    f"{self.path}: invalid JSON: {exc}"
                ) from exc
            if not isinstance(raw, dict):
                raise ReservationStoreError(
                    f"{self.path}: must be a JSON object"
                )
            version = raw.get("version", 1)
            if version != 1:
                raise ReservationStoreError(
                    f"{self.path}: unsupported version {version!r}"
                )
            raw_list = raw.get("reservations", [])
            if not isinstance(raw_list, list):
                raise ReservationStoreError(
                    f"{self.path}: 'reservations' must be a list"
                )
            for entry in raw_list:
                if not isinstance(entry, dict):
                    raise ReservationStoreError(
                        f"{self.path}: reservation entries must be objects"
                    )
                reservation = Reservation.from_dict(entry)
                if reservation.id in self._reservations:
                    raise ReservationStoreError(
                        f"{self.path}: duplicate reservation id "
                        f"{reservation.id!r}"
                    )
                self._reservations[reservation.id] = reservation

    @staticmethod
    def _is_duplicate_active(
        existing: Reservation, candidate: Reservation
    ) -> bool:
        if existing.status != "armed":
            return False
        if existing.account != candidate.account:
            return False
        if existing.kind != candidate.kind:
            return False
        if candidate.kind == "series":
            return (
                existing.event_type_id == candidate.event_type_id
                and existing.weekday == candidate.weekday
                and existing.time == candidate.time
            )
        if candidate.kind == "one_off":
            return (
                existing.event_type_id == candidate.event_type_id
                and existing.partition_date == candidate.partition_date
            )
        return (
            existing.event_type_id == candidate.event_type_id
            and existing.partition_date == candidate.partition_date
            and existing.weekday == candidate.weekday
            and existing.time == candidate.time
        )

    def list(
        self, account: str | None = None, status: str | None = None
    ) -> list[Reservation]:
        with self._lock:
            return [
                r
                for r in self._reservations.values()
                if (account is None or r.account == account)
                and (status is None or r.status == status)
            ]

    def get(self, reservation_id: str) -> Reservation | None:
        with self._lock:
            return self._reservations.get(reservation_id)

    def add(self, reservation: Reservation) -> Reservation:
        with self._lock:
            if reservation.id and reservation.id in self._reservations:
                raise ValueError(
                    f"duplicate reservation id: {reservation.id!r}"
                )
            for existing in self._reservations.values():
                if self._is_duplicate_active(existing, reservation):
                    raise ValueError(
                        "duplicate active reservation for account "
                        f"{reservation.account!r}"
                    )
            now = _now()
            if not reservation.id:
                reservation.id = uuid.uuid4().hex
            reservation.created_at = now
            reservation.updated_at = now
            reservation.events.append(
                {
                    "at": now,
                    "type": "created",
                    "detail": reservation.created_by,
                    "created_by": reservation.created_by,
                }
            )
            self._reservations[reservation.id] = reservation
            self._save_locked()
            return reservation

    def cancel(
        self, reservation_id: str, detail: str = ""
    ) -> Reservation | None:
        with self._lock:
            reservation = self._reservations.get(reservation_id)
            if reservation is None:
                return None
            if reservation.status != "armed":
                raise ValueError(
                    "only armed reservations can be cancelled "
                    f"(status is {reservation.status!r})"
                )
            now = _now()
            reservation.status = "cancelled"
            reservation.updated_at = now
            reservation.events.append(
                {
                    "at": now,
                    "type": "cancelled",
                    "detail": detail,
                    "status": "cancelled",
                }
            )
            self._save_locked()
            return reservation

    def update_status(
        self, reservation_id: str, status: str, detail: str = ""
    ) -> Reservation | None:
        with self._lock:
            if status not in STATUSES:
                raise ValueError(f"invalid status: {status!r}")
            reservation = self._reservations.get(reservation_id)
            if reservation is None:
                return None
            now = _now()
            reservation.status = status
            reservation.updated_at = now
            reservation.events.append(
                {
                    "at": now,
                    "type": "status",
                    "detail": detail,
                    "status": status,
                }
            )
            self._save_locked()
            return reservation

    def record_occurrence(
        self, reservation_id: str, occurrence: dict
    ) -> Reservation | None:
        with self._lock:
            reservation = self._reservations.get(reservation_id)
            if reservation is None:
                return None
            now = _now()
            occurrence.setdefault("at", now)
            reservation.occurrences.append(dict(occurrence))
            reservation.updated_at = now
            self._save_locked()
            return reservation

    def prune_terminal(self, today_int: int) -> int:
        with self._lock:
            changed = False
            removed = 0
            for reservation_id, reservation in list(
                self._reservations.items()
            ):
                if reservation.kind == "series":
                    kept = [
                        o
                        for o in reservation.occurrences
                        if not (
                            isinstance(o, dict)
                            and isinstance(o.get("partition_date"), int)
                            and not isinstance(o.get("partition_date"), bool)
                            and o["partition_date"] < today_int
                        )
                    ]
                    if len(kept) != len(reservation.occurrences):
                        reservation.occurrences = kept
                        changed = True
                elif (
                    reservation.status in _TERMINAL
                    and isinstance(reservation.partition_date, int)
                    and not isinstance(reservation.partition_date, bool)
                    and reservation.partition_date < today_int
                ):
                    del self._reservations[reservation_id]
                    removed += 1
                    changed = True
            if changed:
                self._save_locked()
            return removed

    def _save_locked(self) -> None:
        # Caller must hold self._lock.
        _atomic_write(
            self.path,
            {
                "version": 1,
                "reservations": [
                    r.to_dict() for r in self._reservations.values()
                ],
            },
        )

    def save(self) -> None:
        with self._lock:
            self._save_locked()
