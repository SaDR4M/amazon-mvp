from __future__ import annotations

import sqlite3
from pathlib import Path

from app.services.block_probe import BlockProbeStore


def test_missing_database_returns_empty(tmp_path: Path) -> None:
    store = BlockProbeStore(tmp_path / "missing.sqlite3")
    assert store.runs() == []
    assert store.snapshot() == []


def test_reads_runs_and_attempts(tmp_path: Path) -> None:
    path = tmp_path / "block_probe.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE block_probe_runs (
            id TEXT PRIMARY KEY, egress TEXT, proxy_display TEXT, started_at TEXT,
            finished_at TEXT, interval_s REAL, max_requests INTEGER, urls_json TEXT,
            phase TEXT, status TEXT, attempts_before_block INTEGER,
            successes_before_block INTEGER, first_block_at TEXT, released_at TEXT,
            block_duration_s REAL, block_reason TEXT, last_error TEXT,
            exit_ip_start TEXT, exit_ip_end TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE block_probe_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, seq INTEGER,
            phase TEXT, started_at TEXT, asin TEXT, url TEXT, http_status INTEGER,
            latency_ms INTEGER, transfer_bytes INTEGER, body_bytes INTEGER,
            classification TEXT, reason TEXT
        )
        """
    )
    conn.execute(
        """
        INSERT INTO block_probe_runs
        (id, egress, proxy_display, started_at, interval_s, max_requests, urls_json,
         phase, status, attempts_before_block, successes_before_block,
         first_block_at, released_at, block_duration_s, block_reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "run-1",
            "uae-1",
            "socks5h://127.0.0.1:10001",
            "2026-11-11T10:00:00+00:00",
            10.0,
            20,
            "[]",
            "release",
            "released",
            6,
            5,
            "2026-11-11T10:01:00+00:00",
            "2026-11-11T10:02:00+00:00",
            60.0,
            "status=200 marker=api-services-support",
        ),
    )
    conn.execute(
        """
        INSERT INTO block_probe_attempts
        (run_id, seq, phase, started_at, asin, url, http_status, latency_ms,
         transfer_bytes, body_bytes, classification, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "run-1",
            1,
            "threshold",
            "2026-11-11T10:00:10+00:00",
            "B0CNT61VMZ",
            "https://www.amazon.ae/dp/B0CNT61VMZ",
            200,
            1000,
            4000,
            4102,
            "blocked",
            "marker",
        ),
    )
    conn.commit()
    conn.close()

    store = BlockProbeStore(path)
    runs = store.runs()
    assert len(runs) == 1
    assert runs[0]["status"] == "released"
    assert runs[0]["successes_before_block"] == 5
    attempts = store.attempts("run-1")
    assert len(attempts) == 1
    assert attempts[0]["classification"] == "blocked"
    snapshot = store.snapshot()
    assert snapshot[0]["run"]["id"] == "run-1"
    assert snapshot[0]["attempts"][0]["seq"] == 1
