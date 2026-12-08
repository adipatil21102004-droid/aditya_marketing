import sqlite3
import threading

import pytest

from tara import db


def test_versions_are_immutable(approved_item):
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with db.connect() as conn:
            conn.execute("UPDATE content_versions SET caption = 'hacked'")
    with pytest.raises(sqlite3.IntegrityError):
        with db.connect() as conn:
            conn.execute("DELETE FROM content_versions")


def test_audit_log_append_only(approved_item):
    with pytest.raises(sqlite3.IntegrityError):
        with db.connect() as conn:
            conn.execute("UPDATE audit_log SET action = 'x'")


def test_per_request_connections_handle_concurrent_writes(users):
    errors = []

    def worker(n):
        try:
            for i in range(20):
                with db.connect() as conn:
                    conn.execute("INSERT INTO chat_messages (user_id, role, text, ts) VALUES (?,?,?,?)",
                                 (users["owner"].id, "user", f"{n}-{i}", db.now_iso()))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 160


def test_rollback_on_error(users):
    with pytest.raises(RuntimeError):
        with db.connect() as conn:
            conn.execute("INSERT INTO chat_messages (user_id, role, text, ts) VALUES (?,?,?,?)",
                         (users["owner"].id, "user", "x", db.now_iso()))
            raise RuntimeError("boom")
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 0
