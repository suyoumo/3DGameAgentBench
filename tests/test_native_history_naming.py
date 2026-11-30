"""`native_log` must accept a timestamped sequence under ANY field name.

Measured over 200 real artifacts exporting `__arena_state`: `events` appears 43 times and
`native_history` ZERO, while the same shape -- a non-empty array of timed objects -- is also
exported as `log` (26), `history` (14), `frames` (11), `hist` (10), `exposureEvents` (8),
`setHistory` (4), `contactHistory` (4), `gameHistory` (4).

A field-name whitelist therefore refused genuine temporal evidence because the author named it
`log` instead of `events`, turning a correct temporal PASS into a reported gap. The rule is
structural: a non-empty array of non-empty objects, at least one carrying a time key.
"""
import pytest

from app.services.atomic_scene import _has_native_history


@pytest.mark.parametrize("field", [
    "events", "native_history", "history", "log", "frames", "hist",
    "exposureEvents", "setHistory", "contactHistory", "gameHistory", "trace",
])
def test_a_timestamped_sequence_is_accepted_whatever_it_is_called(field):
    assert _has_native_history({field: [{"t_ms": 0, "count": 1}, {"t_ms": 50, "count": 2}]})


@pytest.mark.parametrize("time_key", ["t", "ts", "time", "at", "frame", "tick", "ms",
                                      "timestamp", "beat", "t_ms", "time_ms", "frame_ticks"])
def test_every_time_key_spelling_counts(time_key):
    assert _has_native_history({"events": [{time_key: 1}]})


@pytest.mark.parametrize("state", [
    {"phase": "battle", "score": 3},      # no array at all
    {"events": []},                        # empty
    {"events": [{}]},                      # no time key on the entry
    {"items": [{"name": "x"}]},            # objects, but no timing
    {"scores": [1, 2]},                    # entries are not objects
    {"events": [{"t": 1}, "not-a-row"]},   # mixed
    None, [], "state",
])
def test_a_snapshot_is_still_refused(state):
    assert _has_native_history(state) is False


def test_one_timed_sequence_among_plain_values_is_enough():
    assert _has_native_history({"phase": "battle", "scores": [1, 2],
                                "log": [{"ts": 1.2, "msg": "serve"}]})
