"""tools/keeper.py: when to start a re-price, and which keeper gives way."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tools.keeper import decide, older_keeper

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _run(i, mins, status="completed"):
    t = (NOW - timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"databaseId": i, "status": status, "startedAt": t, "createdAt": t}


def test_reprice_starts_hourly():
    assert decide([_run(1, 60), _run(2, 300)], NOW)[0]
    assert not decide([_run(1, 300), _run(2, 20)], NOW)[0]     # newest counts, any order
    assert decide([], NOW)[0]


def test_never_queues_behind_a_pending_run():
    for status in ("queued", "in_progress", "pending"):
        assert not decide([_run(1, 90, status), _run(2, 200)], NOW)[0]


def test_keeper_gives_way_only_to_an_older_running_one():
    old = _run(10, 60, "in_progress")
    assert older_keeper(20, 0, [_run(20, 0, "in_progress"), old], NOW) == 10
    assert older_keeper(20, 10, [old], NOW) is None                          # its parent, handing over
    assert older_keeper(5, 0, [old], NOW) is None                            # the other is newer
    assert older_keeper(20, 0, [_run(10, 60)], NOW) is None                  # finished
