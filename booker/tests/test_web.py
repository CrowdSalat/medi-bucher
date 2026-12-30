import asyncio
import datetime as dt
import os
import tempfile
import unittest

import httpx
from fastapi.testclient import TestClient

from booker.auth import Credentials
from booker.client import AuthClient, BookingInfo, ScheduleInstance
from booker.config import Account
from booker.reservations import ReservationStore
from booker.scheduler import Scheduler
from booker.state import AuthStatus, BookedHistory
from booker.web import WebState, build_app


class FakeSchedule:
    def __init__(self, instances):
        self.instances = instances
        self.auth_seen = []

    def fetch(self, facility_id, from_date, to_date, auth=None):
        self.auth_seen.append(auth is not None)
        return self.instances

    def close(self):
        pass


def make_instance():
    return ScheduleInstance(
        id="c-1",
        name="Body Pump",
        event_type_id="evt-1",
        start_date=dt.datetime(2099, 9, 21, 19, 0),
        partition_date=20990921,
        has_layout=False,
        room="Kursraum 1",
        trainer="Steden Julian",
        available_places=3,
        max_participants=35,
        booking_info=BookingInfo(
            booking_opens_on=dt.datetime(2099, 9, 19, 21, 0, tzinfo=dt.timezone.utc),
            booking_user_status="CanBook",
            booking_has_waiting_list=True,
        ),
    )


def make_auth_client(name):
    def handler(req):
        path = req.url.path
        if path.endswith("/login"):
            return httpx.Response(200, json={"bearerToken": "tok"})
        if path.endswith("/Me"):
            return httpx.Response(200, json={"data": {"id": "u-1"}})
        return httpx.Response(200, json={"result": "Booked"})

    return AuthClient(
        name,
        credentials=Credentials("u", "p"),
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )


class WebApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = self._tmp.name
        self.store = ReservationStore(os.path.join(tmp, "reservations.json"))
        self.history = BookedHistory(os.path.join(tmp, "booked_history.json"))
        self.fake_schedule = FakeSchedule([make_instance()])
        self.scheduler = Scheduler(
            facility_id="f",
            account_names=["johanna", "jan"],
            account_tz={"johanna": "Europe/Berlin", "jan": "Europe/Berlin"},
            reservation_source=lambda: self.store.list(status="armed"),
            reservation_store=self.store,
            schedule_client_factory=lambda: self.fake_schedule,
            auth_client_factory=lambda name: make_auth_client(name),
        )
        self.scheduler.history = self.history
        self.scheduler.auth_status = AuthStatus(os.path.join(tmp, "auth_status.json"))
        asyncio.run(self.scheduler.authenticate_all())
        self.wake = asyncio.Event()
        self.state = WebState(
            scheduler=self.scheduler,
            store=self.store,
            accounts=[
                Account(
                    name="johanna",
                    timezone="Europe/Berlin",
                    credentials=Credentials("u", "p"),
                ),
                Account(
                    name="jan",
                    timezone="Europe/Berlin",
                    credentials=Credentials("u", "p"),
                ),
            ],
            wake_event=self.wake,
            operators={"jan"},
        )
        self.client = TestClient(build_app(self.state))

    def _oneoff_payload(self, opens_at):
        return {
            "kind": "one_off",
            "account": "johanna",
            "event_type_id": "evt-1",
            "instance_id": "c-1",
            "partition_date": 20990921,
            "name": "Body Pump",
            "trainer": "Steden Julian",
            "room": "Kursraum 1",
            "start_at": "2099-09-21T19:00:00+02:00",
            "opens_at": opens_at,
        }

    def test_status_shape(self):
        r = self.client.get("/api/status")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["accounts"][0]["name"], "johanna")
        self.assertEqual(data["accounts"][0]["auth_status"], "ok")
        self.assertIsNone(data["next_burst_at"])

    def test_courses_serializes_trainer(self):
        r = self.client.get(
            "/api/courses?from=2099-09-21&to=2099-09-21&account=johanna"
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        # No identity header (local mode): unrestricted, all accounts.
        self.assertEqual(data["accounts"], ["johanna", "jan"])
        inst = data["instances"][0]
        self.assertEqual(inst["trainer"], "Steden Julian")
        self.assertEqual(inst["name"], "Body Pump")
        self.assertEqual(inst["available_places"], 3)
        self.assertTrue(self.fake_schedule.auth_seen[-1])

    def test_courses_unknown_account_400(self):
        r = self.client.get(
            "/api/courses?from=2099-09-21&to=2099-09-21&account=nope"
        )
        self.assertEqual(r.status_code, 400)

    def test_create_oneoff_future_arms_and_wakes(self):
        opens = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat()
        r = self.client.post("/api/reservations", json=self._oneoff_payload(opens))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["status"], "armed")
        self.assertTrue(self.wake.is_set())
        self.assertEqual(len(self.store.list(status="armed")), 1)

    def test_create_oneoff_past_opens_books_now(self):
        opens = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).isoformat()
        r = self.client.post("/api/reservations", json=self._oneoff_payload(opens))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["status"], "booked")
        self.assertTrue(self.history.has("johanna", 20990921, "c-1"))

    def test_create_series(self):
        r = self.client.post(
            "/api/reservations",
            json={
                "kind": "series",
                "account": "johanna",
                "event_type_id": "evt-1",
                "name": "Body Pump",
                "trainer": "Steden Julian",
                "weekday": 1,
                "time": "19:00",
            },
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["kind"], "series")
        self.assertEqual(r.json()["status"], "armed")

    def test_create_duplicate_409(self):
        opens = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat()
        payload = self._oneoff_payload(opens)
        self.assertEqual(self.client.post("/api/reservations", json=payload).status_code, 201)
        self.assertEqual(self.client.post("/api/reservations", json=payload).status_code, 409)

    def test_cancel(self):
        opens = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat()
        created = self.client.post(
            "/api/reservations", json=self._oneoff_payload(opens)
        ).json()
        r = self.client.post(f"/api/reservations/{created['id']}/cancel", json={})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "cancelled")
        r2 = self.client.post(f"/api/reservations/{created['id']}/cancel", json={})
        self.assertEqual(r2.status_code, 409)

    def test_create_unknown_account_400(self):
        payload = self._oneoff_payload("2099-09-19T21:00:00+02:00")
        payload["account"] = "nope"
        self.assertEqual(self.client.post("/api/reservations", json=payload).status_code, 400)

    def test_list_reservations(self):
        opens = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1)).isoformat()
        self.client.post("/api/reservations", json=self._oneoff_payload(opens))
        r = self.client.get("/api/reservations?account=johanna")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()["reservations"]), 1)
        self.assertEqual(self.client.get("/api/reservations?account=nope").status_code, 400)

    def test_mapped_user_scoped_to_own_account(self):
        headers = {"X-Auth-Request-User": "johanna"}
        r = self.client.get(
            "/api/courses?from=2099-09-21&to=2099-09-21&account=johanna",
            headers=headers,
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["accounts"], ["johanna"])
        r = self.client.get(
            "/api/courses?from=2099-09-21&to=2099-09-21&account=jan",
            headers=headers,
        )
        self.assertEqual(r.status_code, 403)
        status = self.client.get("/api/status", headers=headers).json()
        self.assertEqual(status["identity"]["user"], "johanna")
        self.assertFalse(status["identity"]["operator"])
        self.assertEqual([a["name"] for a in status["accounts"]], ["johanna"])

    def test_unmapped_user_forbidden(self):
        headers = {"X-Auth-Request-User": "mallory"}
        r = self.client.get(
            "/api/courses?from=2099-09-21&to=2099-09-21&account=johanna",
            headers=headers,
        )
        self.assertEqual(r.status_code, 403)
        status = self.client.get("/api/status", headers=headers).json()
        self.assertEqual(status["accounts"], [])

    def test_operator_sees_all_accounts(self):
        headers = {"X-Auth-Request-User": "jan"}
        r = self.client.get(
            "/api/courses?from=2099-09-21&to=2099-09-21&account=johanna",
            headers=headers,
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["accounts"], ["johanna", "jan"])
        status = self.client.get("/api/status", headers=headers).json()
        self.assertTrue(status["identity"]["operator"])

    def test_create_for_other_account_forbidden(self):
        payload = self._oneoff_payload("2099-09-19T21:00:00+02:00")
        payload["account"] = "jan"
        r = self.client.post(
            "/api/reservations",
            json=payload,
            headers={"X-Auth-Request-User": "johanna"},
        )
        self.assertEqual(r.status_code, 403)

    def test_frontend_served(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("app.js", r.text)


if __name__ == "__main__":
    unittest.main()
