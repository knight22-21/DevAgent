"""v1_sessions must page over every session, not a fixed first page (issue #130).

The store and the DB connection are replaced inside each test, so nothing here touches a database
file: the assertions are about the handler's own paging — `total`, the `offset` window, and the
width of the `IN (...)` lists it sends.
"""

from __future__ import annotations

import contextlib
import sqlite3

from devagent.server import fastapi_app

_SCHEMA = """
CREATE TABLE events (
    session_id TEXT, seq INTEGER, role TEXT, content TEXT, tool_calls TEXT,
    tool_call_id TEXT, tool_name TEXT, tokens_in INTEGER, tokens_out INTEGER,
    created_at REAL, is_compressed INTEGER DEFAULT 0
);
CREATE TABLE task_graph (session_id TEXT, id TEXT, status TEXT);
"""


def _sessions(count, project="/p", status=None):
    rows = []
    for i in range(count):
        rows.append(
            {
                "id": "s-%04d" % i,
                "project": project,
                "model": "m",
                "provider": "p",
                "title": "t%d" % i,
                "created_at": 1.0,
                "updated_at": float(count - i),   # newest first, so id order is the scan order
                "metadata": {"status": status} if status else {},
            }
        )
    return rows


class _RecordingConn:
    """Passes queries through to an in-memory database and remembers how wide each list was."""

    def __init__(self, conn, widths):
        self._conn = conn
        self._widths = widths

    def execute(self, sql, params=()):
        self._widths.append(len(params))
        return self._conn.execute(sql, params)


def _install(monkeypatch, sessions):
    widths = []

    def fake_list_sessions(limit=50, offset=0, db_path=None):
        return [dict(s) for s in sessions[offset:offset + limit]]

    @contextlib.contextmanager
    def fake_db():
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        try:
            yield _RecordingConn(conn, widths)
        finally:
            conn.close()

    monkeypatch.setattr(fastapi_app.session_store, "list_sessions", fake_list_sessions)
    monkeypatch.setattr(fastapi_app, "_db", fake_db)
    return widths


def test_the_tail_of_a_large_table_is_reachable(monkeypatch) -> None:
    _install(monkeypatch, _sessions(520))

    page = fastapi_app.v1_sessions(limit=20, offset=500)

    assert page["total"] == 520, page["total"]
    assert [s["id"] for s in page["sessions"]] == ["s-%04d" % i for i in range(500, 520)]


def test_total_counts_every_session_not_the_first_page(monkeypatch) -> None:
    _install(monkeypatch, _sessions(520))

    page = fastapi_app.v1_sessions(limit=20, offset=0)

    assert page["total"] == 520, page["total"]
    assert [s["id"] for s in page["sessions"]] == ["s-%04d" % i for i in range(20)]


def test_the_window_is_the_requested_one(monkeypatch) -> None:
    _install(monkeypatch, _sessions(40))

    page = fastapi_app.v1_sessions(limit=5, offset=17)

    assert [s["id"] for s in page["sessions"]] == ["s-%04d" % i for i in range(17, 22)]
    assert page["total"] == 40


def test_in_lists_stay_under_sqlites_variable_limit(monkeypatch) -> None:
    widths = _install(monkeypatch, _sessions(1200))

    page = fastapi_app.v1_sessions(limit=1000, offset=0)

    assert page["total"] == 1200
    assert len(page["sessions"]) == 1000
    assert widths, "the handler sent no query"
    assert max(widths) <= fastapi_app._MAX_IDS, widths
    # one token query and one orchestrate query per chunk, so the ids add up once per pair
    assert sum(widths) == 1000 * 2, sum(widths)


def test_a_status_filter_still_selects_only_that_status(monkeypatch) -> None:
    sessions = _sessions(520)
    for row in sessions[:30]:
        row["metadata"] = {"status": "running"}
    _install(monkeypatch, sessions)

    page = fastapi_app.v1_sessions(status="running", limit=50, offset=0)

    assert page["total"] == 30, page["total"]
    assert all(s["status"] == "running" for s in page["sessions"])


def test_a_project_filter_still_matches_on_substring(monkeypatch) -> None:
    sessions = _sessions(10)
    for row in sessions[:4]:
        row["project"] = "/work/other"
    _install(monkeypatch, sessions)

    page = fastapi_app.v1_sessions(project="OTHER", limit=50, offset=0)

    assert page["total"] == 4, page["total"]
    assert all(s["project"] == "/work/other" for s in page["sessions"])


def test_an_empty_table_answers_with_an_empty_page(monkeypatch) -> None:
    _install(monkeypatch, [])

    page = fastapi_app.v1_sessions()

    assert page == {"sessions": [], "total": 0}
