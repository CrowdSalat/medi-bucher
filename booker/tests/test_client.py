import unittest

from booker.client import _parse_instance


def _raw(**overrides) -> dict:
    raw = {
        "id": "cls-1",
        "startDate": "2026-12-29T10:00:00",
        "partitionDate": 20261229,
    }
    raw.update(overrides)
    return raw


class ParseInstanceTrainerTests(unittest.TestCase):
    def test_trainer_populated_from_assigned_to(self):
        instance = _parse_instance(_raw(assignedTo="Steden Julian"))
        self.assertEqual(instance.trainer, "Steden Julian")

    def test_trainer_missing_assigned_to(self):
        instance = _parse_instance(_raw())
        self.assertEqual(instance.trainer, "")

    def test_trainer_null_assigned_to(self):
        instance = _parse_instance(_raw(assignedTo=None))
        self.assertEqual(instance.trainer, "")


if __name__ == "__main__":
    unittest.main()
