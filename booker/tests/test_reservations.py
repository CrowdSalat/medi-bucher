import datetime as dt
import json
import os
import tempfile
import unittest

from booker.reservations import (
    STATUSES,
    Reservation,
    ReservationStore,
    ReservationStoreError,
)


class ReservationStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "reservations.json")

    def store(self) -> ReservationStore:
        return ReservationStore(self.path)

    def one_off(self, **overrides) -> Reservation:
        fields = {
            "id": "",
            "kind": "one_off",
            "account": "jan",
            "event_type_id": "evt-1",
            "instance_id": "inst-1",
            "partition_date": 20260921,
            "name": "Pilates",
            "trainer": "Anna",
            "room": "Room 1",
            "start_at": "2026-09-21T07:00:00+02:00",
            "opens_at": "2026-09-14T07:00:00+02:00",
            "created_by": "jan",
        }
        fields.update(overrides)
        return Reservation(**fields)

    def series(self, **overrides) -> Reservation:
        fields = {
            "id": "",
            "kind": "series",
            "account": "jan",
            "event_type_id": "evt-1",
            "name": "Yoga",
            "trainer": "Ben",
            "room": "Room 2",
            "weekday": 1,
            "time": "07:00",
            "created_by": "anna",
        }
        fields.update(overrides)
        return Reservation(**fields)

    def test_missing_file_starts_empty(self):
        store = self.store()
        self.assertEqual(store.list(), [])
        self.assertIsNone(store.get("nope"))
        self.assertFalse(os.path.exists(self.path))

    def test_add_and_reload_round_trip(self):
        store = self.store()
        reservation = store.add(self.one_off(priority=2, waitlist_if_full=True))

        self.assertEqual(len(reservation.id), 32)
        int(reservation.id, 16)
        dt.datetime.fromisoformat(reservation.created_at)
        dt.datetime.fromisoformat(reservation.updated_at)
        self.assertEqual(reservation.events[0]["type"], "created")
        self.assertEqual(reservation.events[0]["created_by"], "jan")
        dt.datetime.fromisoformat(reservation.events[0]["at"])

        with open(self.path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        self.assertEqual(raw["version"], 1)
        self.assertEqual(len(raw["reservations"]), 1)

        fresh = self.store()
        loaded = fresh.get(reservation.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded, reservation)
        self.assertEqual(loaded.priority, 2)
        self.assertTrue(loaded.waitlist_if_full)
        self.assertEqual(loaded.instance_id, "inst-1")
        self.assertEqual(loaded.partition_date, 20260921)
        self.assertEqual(loaded.start_at, "2026-09-21T07:00:00+02:00")

    def test_to_dict_from_dict_round_trip_and_tolerant(self):
        reservation = self.one_off(
            id="r1",
            events=[{"at": "2026-01-01T00:00:00+00:00", "type": "created", "detail": ""}],
        )
        self.assertEqual(Reservation.from_dict(reservation.to_dict()), reservation)

        sparse = Reservation.from_dict(
            {"id": "r2", "kind": "one_off", "account": "anna"}
        )
        self.assertEqual(sparse.status, "armed")
        self.assertEqual(sparse.event_type_id, "")
        self.assertIsNone(sparse.partition_date)
        self.assertEqual(sparse.priority, 1)
        self.assertEqual(sparse.events, [])
        self.assertEqual(sparse.occurrences, [])

    def test_duplicate_active_one_off_rejected(self):
        store = self.store()
        store.add(self.one_off())
        with self.assertRaises(ValueError):
            store.add(self.one_off(instance_id="inst-2"))
        self.assertEqual(len(store.list()), 1)

    def test_duplicate_active_series_rejected(self):
        store = self.store()
        store.add(self.series())
        with self.assertRaises(ValueError):
            store.add(self.series())
        self.assertEqual(len(store.list()), 1)

    def test_duplicate_key_scoping(self):
        store = self.store()
        store.add(self.one_off())
        # Different account, partition_date, event_type_id, or weekday/time
        # are all distinct reservations.
        store.add(self.one_off(account="anna"))
        store.add(self.one_off(partition_date=20260928))
        store.add(self.one_off(event_type_id="evt-2"))
        store.add(self.series())
        store.add(self.series(weekday=2))
        store.add(self.series(time="08:00"))
        # A series never duplicates a one_off even with a shared type id.
        self.assertEqual(len(store.list()), 7)

    def test_duplicate_allowed_after_cancel(self):
        store = self.store()
        first = store.add(self.one_off())
        store.cancel(first.id)

        second = store.add(self.one_off())
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(len(store.list()), 2)

        first_series = store.add(self.series())
        store.cancel(first_series.id)
        second_series = store.add(self.series())
        self.assertNotEqual(first_series.id, second_series.id)

    def test_duplicate_allowed_after_existing_not_armed(self):
        store = self.store()
        first = store.add(self.one_off())
        store.update_status(first.id, "booked")
        second = store.add(self.one_off())
        self.assertNotEqual(first.id, second.id)

    def test_cancel_only_from_armed(self):
        store = self.store()
        armed = store.add(self.one_off())
        cancelled = store.cancel(armed.id, detail="changed mind")
        self.assertIs(cancelled, armed)
        self.assertEqual(cancelled.status, "cancelled")
        self.assertEqual(cancelled.events[-1]["type"], "cancelled")
        self.assertEqual(cancelled.events[-1]["detail"], "changed mind")
        dt.datetime.fromisoformat(cancelled.events[-1]["at"])
        dt.datetime.fromisoformat(cancelled.updated_at)

        with self.assertRaises(ValueError):
            store.cancel(armed.id)

        booked = store.add(self.one_off(partition_date=20260928))
        store.update_status(booked.id, "booked")
        with self.assertRaises(ValueError):
            store.cancel(booked.id)
        self.assertEqual(store.get(booked.id).status, "booked")

        self.assertIsNone(store.cancel("unknown-id"))
        # Cancel persisted.
        self.assertEqual(self.store().get(armed.id).status, "cancelled")

    def test_cancel_series_from_armed(self):
        store = self.store()
        reservation = store.add(self.series())
        store.cancel(reservation.id)
        self.assertEqual(reservation.status, "cancelled")

    def test_update_status_validation_and_event(self):
        store = self.store()
        reservation = store.add(self.one_off())

        with self.assertRaises(ValueError):
            store.update_status(reservation.id, "bogus")
        for status in STATUSES:
            store.add(
                self.one_off(
                    event_type_id=f"evt-{status}", partition_date=20261001
                )
            )

        updated = store.update_status(
            reservation.id, "waitlisted", detail="class full"
        )
        self.assertEqual(updated.status, "waitlisted")
        self.assertEqual(updated.events[-1]["type"], "status")
        self.assertEqual(updated.events[-1]["detail"], "class full")
        self.assertEqual(updated.events[-1]["status"], "waitlisted")
        dt.datetime.fromisoformat(updated.events[-1]["at"])
        dt.datetime.fromisoformat(updated.updated_at)

        self.assertIsNone(store.update_status("unknown-id", "booked"))
        self.assertEqual(
            self.store().get(reservation.id).events[-1]["detail"],
            "class full",
        )

    def test_record_occurrence_appends_without_status_change(self):
        store = self.store()
        reservation = store.add(self.series())
        store.update_status(reservation.id, "armed")

        result = store.record_occurrence(
            reservation.id,
            {
                "partition_date": 20260921,
                "instance_id": "inst-9",
                "start_at": "2026-09-21T07:00:00+02:00",
                "opens_at": "2026-09-14T07:00:00+02:00",
                "status": "booked",
                "detail": "ok",
            },
        )
        self.assertIs(result, reservation)
        self.assertEqual(reservation.status, "armed")
        self.assertEqual(len(reservation.occurrences), 1)
        occurrence = reservation.occurrences[0]
        self.assertEqual(occurrence["instance_id"], "inst-9")
        dt.datetime.fromisoformat(occurrence["at"])
        dt.datetime.fromisoformat(reservation.updated_at)

        # An existing "at" is preserved.
        store.record_occurrence(
            reservation.id,
            {
                "partition_date": 20260928,
                "at": "2026-09-21T00:00:00+00:00",
                "status": "skipped",
            },
        )
        self.assertEqual(
            reservation.occurrences[1]["at"], "2026-09-21T00:00:00+00:00"
        )

        self.assertIsNone(
            store.record_occurrence("unknown-id", {"partition_date": 1})
        )
        loaded = self.store().get(reservation.id)
        self.assertEqual(len(loaded.occurrences), 2)
        self.assertEqual(loaded.status, "armed")

    def test_prune_terminal(self):
        store = self.store()
        today = 20260915

        old_booked = store.add(
            self.one_off(event_type_id="old-booked", partition_date=20260910)
        )
        store.update_status(old_booked.id, "booked")

        old_failed = store.add(
            self.one_off(event_type_id="old-failed", partition_date=20260911)
        )
        store.update_status(old_failed.id, "failed")

        old_skipped = store.add(
            self.one_off(event_type_id="old-skipped", partition_date=20260912)
        )
        store.update_status(old_skipped.id, "skipped")

        old_cancelled = store.add(
            self.one_off(event_type_id="old-cancelled", partition_date=20260913)
        )
        store.cancel(old_cancelled.id)

        old_armed = store.add(
            self.one_off(event_type_id="old-armed", partition_date=20260910)
        )
        old_waitlisted = store.add(
            self.one_off(
                event_type_id="old-waitlisted", partition_date=20260910
            )
        )
        store.update_status(old_waitlisted.id, "waitlisted")

        future_booked = store.add(
            self.one_off(event_type_id="future-booked", partition_date=20260921)
        )
        store.update_status(future_booked.id, "booked")

        series = store.add(self.series())
        for partition, status in (
            (20260907, "booked"),
            (20260914, "failed"),
            (20260915, "booked"),
            (20260921, "armed"),
        ):
            store.record_occurrence(
                series.id,
                {"partition_date": partition, "status": status},
            )

        removed = store.prune_terminal(today)
        self.assertEqual(removed, 4)
        remaining_ids = {r.id for r in store.list()}
        for gone in (old_booked, old_failed, old_skipped, old_cancelled):
            self.assertNotIn(gone.id, remaining_ids)
        for kept in (old_armed, old_waitlisted, future_booked, series):
            self.assertIn(kept.id, remaining_ids)
        self.assertEqual(
            [o["partition_date"] for o in series.occurrences],
            [20260915, 20260921],
        )

        # Prune persisted; a second prune removes nothing.
        self.assertEqual(store.prune_terminal(today), 0)
        loaded = self.store()
        self.assertEqual(len(loaded.list()), 4)
        self.assertEqual(
            [o["partition_date"] for o in loaded.get(series.id).occurrences],
            [20260915, 20260921],
        )

    def test_prune_keeps_series_itself_even_if_terminal(self):
        store = self.store()
        series = store.add(self.series())
        store.record_occurrence(
            series.id, {"partition_date": 20260101, "status": "booked"}
        )
        store.update_status(series.id, "cancelled")
        self.assertEqual(store.prune_terminal(20260915), 0)
        self.assertIsNotNone(store.get(series.id))
        self.assertEqual(store.get(series.id).occurrences, [])

    def test_list_filters(self):
        store = self.store()
        jan_armed = store.add(self.one_off())
        jan_booked = store.add(self.one_off(partition_date=20260928))
        store.update_status(jan_booked.id, "booked")
        anna_armed = store.add(self.one_off(account="anna"))

        self.assertEqual(
            {r.id for r in store.list(account="jan")},
            {jan_armed.id, jan_booked.id},
        )
        self.assertEqual(
            {r.id for r in store.list(status="armed")},
            {jan_armed.id, anna_armed.id},
        )
        self.assertEqual(
            [r.id for r in store.list(account="jan", status="booked")],
            [jan_booked.id],
        )
        self.assertEqual(store.list(account="nobody"), [])
        self.assertEqual(len(store.list()), 3)

    def test_corrupt_file_raises(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("not json {{{")
        with self.assertRaises(ReservationStoreError):
            self.store()

    def test_non_dict_file_raises(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump([1, 2, 3], fh)
        with self.assertRaises(ReservationStoreError):
            self.store()

    def test_future_version_raises(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "reservations": []}, fh)
        with self.assertRaises(ReservationStoreError):
            self.store()

    def test_store_error_is_value_error(self):
        self.assertTrue(issubclass(ReservationStoreError, ValueError))

    def test_save_is_atomic_no_tmp_left(self):
        store = self.store()
        store.add(self.one_off())
        store.save()
        leftovers = [
            p for p in os.listdir(self._tmp.name) if p != "reservations.json"
        ]
        self.assertEqual(leftovers, [])

    def test_explicit_id_preserved_on_add(self):
        store = self.store()
        reservation = store.add(self.one_off(id="fixed-id"))
        self.assertEqual(reservation.id, "fixed-id")
        self.assertEqual(self.store().get("fixed-id"), reservation)


if __name__ == "__main__":
    unittest.main()
