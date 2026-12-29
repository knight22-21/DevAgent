"""Concurrency test for append_event() seq numbering (issue #98).

Verifies that concurrent workers calling append_event() simultaneously
do not produce duplicate sequence numbers due to TOCTOU race conditions.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from devagent.session import store


def test_concurrent_append_event_distinct_seq(tmp_path: Path) -> None:
    db = tmp_path / "test_events.db"
    store.init_schema(db_path=db)
    session_id = "test-concurrent-session"

    store.create_session(session_id, project="test", db_path=db)

    num_events = 24

    def worker(i: int) -> int:
        return store.append_event(
            session_id=session_id,
            role="user" if i % 2 == 0 else "assistant",
            content=f"Message {i}",
            db_path=db,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        seqs = list(pool.map(worker, range(num_events)))

    # Every seq must be unique
    assert len(seqs) == len(set(seqs)) == num_events
    # Seqs must span 0 through num_events - 1 without gaps
    assert sorted(seqs) == list(range(num_events))

    # Verify rows stored in database match in order
    events = store.get_events(session_id, db_path=db)
    stored_seqs = [e["seq"] for e in events]
    assert stored_seqs == list(range(num_events))


def test_concurrent_copy_session_events_distinct_seq(tmp_path: Path) -> None:
    """Copies into one target from several threads at once must not interleave their seq values (issue #119)."""
    db = tmp_path / "test_copy.db"
    store.init_schema(db_path=db)
    store.create_session("copy-src", project="test", db_path=db)
    store.create_session("copy-dst", project="test", db_path=db)

    source_events = 8
    for i in range(source_events):
        store.append_event(
            session_id="copy-src",
            role="user" if i % 2 == 0 else "assistant",
            content=f"Message {i}",
            db_path=db,
        )

    copiers = 4

    def worker(_: int) -> int:
        return store.copy_session_events("copy-src", "copy-dst", db_path=db)

    with ThreadPoolExecutor(max_workers=copiers) as pool:
        copied = list(pool.map(worker, range(copiers)))

    assert copied == [source_events] * copiers, copied

    stored_seqs = [e["seq"] for e in store.get_events("copy-dst", db_path=db)]
    # every copy landed, and no seq was handed out twice
    assert len(stored_seqs) == source_events * copiers
    assert len(set(stored_seqs)) == len(stored_seqs)
    # and the seqs are the contiguous block 0..n-1, with no gaps and nothing reordered
    assert sorted(stored_seqs) == list(range(source_events * copiers))


def test_copy_into_a_target_that_already_has_events_appends(tmp_path: Path) -> None:
    """A copy into a session that already has events continues after them instead of colliding at seq 0."""
    db = tmp_path / "test_copy_nonempty.db"
    store.init_schema(db_path=db)
    store.create_session("append-src", project="test", db_path=db)
    store.create_session("append-dst", project="test", db_path=db)

    for i in range(2):
        store.append_event("append-src", role="user", content=f"src {i}", db_path=db)
    for i in range(3):
        store.append_event("append-dst", role="user", content=f"dst {i}", db_path=db)

    assert store.copy_session_events("append-src", "append-dst", db_path=db) == 2

    events = store.get_events("append-dst", db_path=db)
    assert [e["seq"] for e in events] == [0, 1, 2, 3, 4]
    assert [e["content"] for e in events] == ["dst 0", "dst 1", "dst 2", "src 0", "src 1"]
