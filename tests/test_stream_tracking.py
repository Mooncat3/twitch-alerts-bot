import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from stream_tracking import choose_tracking_snapshot, fill_missing_tracking


def snapshot(row_id, **fields):
    defaults = dict(stream_id=None, user_login=None, display_name=None, is_full=None, viewers_data=None,
                    title_history=None, category_history=None)
    return SimpleNamespace(id=row_id, **(defaults | fields))


class StreamTrackingTests(unittest.TestCase):
    def test_bind_current_legacy_snapshot_and_fill_only_missing_data(self):
        current = snapshot(1, is_full=False, viewers_data={"avg": 0, "max": 8},
                           title_history=["Recorded title"], category_history=[{"Game": 101}])
        selected = choose_tracking_snapshot([current], stream_id="current", started_at=100)
        self.assertIs(selected, current)
        fill_missing_tracking(selected, stream_id="current", user_login="login", display_name="Display",
                              is_full=True, viewers_data={"avg": 3, "count": 5, "max": 20},
                              title_history=["Replacement title"], category_history=[{"Wrong game": 105}])
        self.assertEqual((current.stream_id, current.user_login, current.display_name), ("current", "login", "Display"))
        self.assertEqual(current.viewers_data, {"avg": 0, "max": 8, "count": 5})
        self.assertIs(current.is_full, False)
        self.assertEqual(current.title_history, ["Recorded title"])
        self.assertEqual(current.category_history, [{"Game": 101}])

    def test_reimport_without_broadcast_id_matches_the_most_recent_row(self):
        previous = snapshot(1, stream_id="previous")
        current = snapshot(2, stream_id="current", category_history=[])
        self.assertIs(choose_tracking_snapshot([current, previous]), current)
        fill_missing_tracking(current, category_history=[{"Game": 100}])
        self.assertEqual(current.category_history, [{"Game": 100}])
        self.assertIsNone(previous.category_history)

    def test_known_different_broadcast_and_older_unbound_samples_are_not_reused(self):
        previous = snapshot(1, stream_id="previous")
        unbound = snapshot(2, category_history=[{"Old game": 99}])
        self.assertIsNone(choose_tracking_snapshot([previous, unbound], stream_id="current", started_at=100))
        with self.assertRaises(ValueError):
            fill_missing_tracking(previous, stream_id="current")
        self.assertEqual(previous.stream_id, "previous")
        self.assertIsNone(unbound.stream_id)

    def test_exact_broadcast_wins_over_an_unbound_row(self):
        current = snapshot(1, stream_id="current")
        unbound = snapshot(2, is_full=True, viewers_data={"count": 50})
        self.assertIs(choose_tracking_snapshot([current, unbound], stream_id="current"), current)

    def test_does_not_assign_current_display_name_to_an_old_login(self):
        current = snapshot(1, stream_id="current", user_login="old_login")
        fill_missing_tracking(current, user_login="new_login", display_name="New Display")
        self.assertEqual(current.user_login, "old_login")
        self.assertIsNone(current.display_name)
