"""Unit and HTTP contract tests for server.metrics and GET /api/stats."""

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import server.metrics as metrics


@pytest.fixture(autouse=True)
def _clean_metrics():
    metrics.reset_metrics()
    yield
    metrics.reset_metrics()


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(metrics.router)
    return TestClient(app)


def test_initial_snapshot_shape():
    client = _make_client()
    res = client.get("/api/stats")
    assert res.status_code == 200
    body = res.json()

    assert set(body.keys()) == {
        "active_connections",
        "messages_total",
        "messages_per_sec",
        "bytes_in_per_sec",
        "bytes_out_per_sec",
        "uptime_sec",
    }
    assert body["active_connections"] == {"total": 0, "ws": 0, "sse": 0}
    assert body["messages_total"] == 0
    assert body["messages_per_sec"] == 0.0
    assert body["bytes_in_per_sec"] == 0.0
    assert body["bytes_out_per_sec"] == 0.0
    assert body["uptime_sec"] >= 0.0


def test_connection_counters_and_clamp():
    metrics.record_connect("ws")
    metrics.record_connect("ws")
    metrics.record_connect("sse")
    snap = metrics.get_snapshot()
    assert snap["active_connections"] == {"total": 3, "ws": 2, "sse": 1}

    metrics.record_disconnect("ws")
    metrics.record_disconnect("sse")
    metrics.record_disconnect("sse")  # should clamp at 0, never negative
    snap = metrics.get_snapshot()
    assert snap["active_connections"] == {"total": 1, "ws": 1, "sse": 0}


def test_invalid_protocol_raises():
    with pytest.raises(ValueError):
        metrics.record_connect("http")
    with pytest.raises(ValueError):
        metrics.record_disconnect("unknown")


def test_message_and_byte_rates_over_sliding_window(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(metrics.time, "monotonic", lambda: clock[0])
    metrics.reset_metrics()

    clock[0] = 101.0
    metrics.record_message(10)
    metrics.record_bytes_in(500)
    metrics.record_bytes_out(1000)

    snap = metrics.get_snapshot()
    assert snap["messages_total"] == 10
    assert snap["messages_per_sec"] == pytest.approx(10 / metrics.STATS_WINDOW_SEC, abs=0.01)
    assert snap["bytes_in_per_sec"] == pytest.approx(500 / metrics.STATS_WINDOW_SEC, abs=0.01)
    assert snap["bytes_out_per_sec"] == pytest.approx(1000 / metrics.STATS_WINDOW_SEC, abs=0.01)
    assert snap["uptime_sec"] == 1.0

    # Advance past the sliding window: rates drop to 0, messages_total stays 10
    clock[0] = 101.0 + metrics.STATS_WINDOW_SEC + 0.1
    snap_after = metrics.get_snapshot()
    assert snap_after["messages_total"] == 10
    assert snap_after["messages_per_sec"] == 0.0
    assert snap_after["bytes_in_per_sec"] == 0.0
    assert snap_after["bytes_out_per_sec"] == 0.0


def test_non_positive_counts_are_ignored():
    metrics.record_message(0)
    metrics.record_message(-5)
    metrics.record_bytes_in(0)
    metrics.record_bytes_out(-10)

    snap = metrics.get_snapshot()
    assert snap["messages_total"] == 0
    assert snap["messages_per_sec"] == 0.0
    assert snap["bytes_in_per_sec"] == 0.0
    assert snap["bytes_out_per_sec"] == 0.0
