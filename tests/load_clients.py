"""Async load generator and performance benchmark tool for CSEN 503 chat server.

Simulates N concurrent WebSocket (Protocol A) or HTTP+SSE (Protocol B) clients,
measures sender-side round-trip time (RTT) from send to server ack, computes
median / p95 RTT and throughput, writes raw and summary CSVs under
tests/results/, and optionally generates PNG charts with matplotlib.

Examples:
    py tests/load_clients.py --url http://127.0.0.1:8000 --protocol ws --clients 4 --size 128 --samples 20 --label proto_ws
    py tests/load_clients.py --url http://127.0.0.1:8000 --protocol sse --clients 4 --size 128 --samples 20 --label proto_sse
    py tests/load_clients.py --plot-only
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
import time
from typing import Optional
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import websockets


DEFAULT_RESULTS_DIR = Path("tests") / "results"
SUMMARY_CSV_NAME = "summary.csv"

SUMMARY_FIELDS = [
    "timestamp",
    "run_id",
    "label",
    "protocol",
    "kind",
    "url",
    "clients",
    "size_bytes",
    "samples_requested",
    "samples_ok",
    "errors",
    "delivered_total",
    "elapsed_sec",
    "min_rtt_ms",
    "mean_rtt_ms",
    "median_rtt_ms",
    "p95_rtt_ms",
    "max_rtt_ms",
    "throughput_msg_per_sec",
    "throughput_bytes_per_sec",
]

SAMPLE_FIELDS = [
    "run_id",
    "label",
    "protocol",
    "kind",
    "clients",
    "size_bytes",
    "sample_idx",
    "client_idx",
    "msg_id",
    "seq",
    "rtt_ms",
    "ok",
    "error",
]


@dataclass
class ClientAccount:
    idx: int
    user_id: int
    username: str
    token: str


@dataclass
class SampleResult:
    sample_idx: int
    client_idx: int
    msg_id: str
    seq: Optional[int]
    rtt_ms: Optional[float]
    ok: bool
    error: str = ""


def _to_ws_url(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.startswith("https://"):
        return "wss://" + clean[len("https://") :] + "/ws"
    if clean.startswith("http://"):
        return "ws://" + clean[len("http://") :] + "/ws"
    raise ValueError(f"Unsupported URL scheme: {base_url}")


def _build_payload(sample_idx: int, size_bytes: int) -> str:
    """Return an exact UTF-8 payload of `size_bytes` ASCII characters (<= 2000)."""
    prefix = f"m{sample_idx:04d}:"
    if size_bytes <= len(prefix):
        return "x" * size_bytes
    return prefix + ("x" * (size_bytes - len(prefix)))


def _percentile(sorted_values: list[float], pct: float) -> float:
    """Linear-interpolated percentile on an already sorted non-empty list."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = rank - lo
    return sorted_values[lo] + frac * (sorted_values[hi] - sorted_values[lo])


async def register_and_login_clients(
    base_url: str,
    num_clients: int,
    run_id: str,
) -> list[ClientAccount]:
    """Create and authenticate N fresh users for an isolated load test run."""
    password = "loadtest_pw"
    accounts: list[ClientAccount] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        for idx in range(num_clients):
            # Keep username <= 20 chars per server/config.py MAX_USERNAME_LENGTH.
            username = f"lc{run_id[:6]}{idx}"
            reg_resp = await client.post(
                "/api/register",
                json={"username": username, "password": password},
            )
            if reg_resp.status_code not in (201, 409):
                raise RuntimeError(
                    f"Register failed for {username}: {reg_resp.status_code} {reg_resp.text}"
                )

            login_resp = await client.post(
                "/api/login",
                json={"username": username, "password": password},
            )
            if login_resp.status_code != 200:
                raise RuntimeError(
                    f"Login failed for {username}: {login_resp.status_code} {login_resp.text}"
                )
            data = login_resp.json()
            accounts.append(
                ClientAccount(
                    idx=idx,
                    user_id=int(data["user_id"]),
                    username=data["username"],
                    token=data["token"],
                )
            )
    return accounts


async def create_load_group(
    base_url: str,
    accounts: list[ClientAccount],
    run_id: str,
) -> int:
    """Create a group containing all simulated clients (requires >= 3 accounts)."""
    if len(accounts) < 3:
        raise ValueError("Group mode requires at least 3 clients")
    creator = accounts[0]
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        resp = await client.post(
            "/api/groups",
            headers={"Authorization": f"Bearer {creator.token}"},
            json={
                "name": f"loadgrp-{run_id[:6]}",
                "member_ids": [acc.user_id for acc in accounts],
            },
        )
        if resp.status_code != 201:
            raise RuntimeError(f"Group creation failed: {resp.status_code} {resp.text}")
        return int(resp.json()["group_id"])


class WsLoadClient:
    """Protocol A (WebSocket + JSON) simulated client."""

    def __init__(self, ws_url: str, account: ClientAccount) -> None:
        self.ws_url = ws_url
        self.account = account
        self.ws = None
        self.pending_acks: dict[str, asyncio.Future[tuple[float, int]]] = {}
        self.delivered_count = 0
        self._reader_task: Optional[asyncio.Task[None]] = None

    async def connect(self) -> None:
        self.ws = await websockets.connect(
            self.ws_url,
            open_timeout=15.0,
            ping_interval=5.0,
            ping_timeout=5.0,
            max_size=2**20,
        )
        hello = {"type": "hello", "token": self.account.token, "last_seq": 0}
        await self.ws.send(json.dumps(hello))

        saw_hello_ok = False
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=15.0)
            frame = json.loads(raw)
            ftype = frame.get("type")
            if ftype == "hello_ok":
                saw_hello_ok = True
            elif ftype == "sync_done":
                if not saw_hello_ok:
                    raise RuntimeError("WS received sync_done before hello_ok")
                break
            elif ftype == "error":
                raise RuntimeError(f"WS handshake error: {frame}")

        self._reader_task = asyncio.create_task(self._reader_loop())

    async def _reader_loop(self) -> None:
        assert self.ws is not None
        try:
            async for raw in self.ws:
                recv_at = time.perf_counter()
                frame = json.loads(raw)
                ftype = frame.get("type")
                if ftype == "ack":
                    msg_id = frame.get("id")
                    fut = self.pending_acks.pop(msg_id, None)
                    if fut is not None and not fut.done():
                        fut.set_result((recv_at, int(frame["seq"])))
                elif ftype == "deliver":
                    self.delivered_count += 1
                elif ftype == "error":
                    ref_id = frame.get("ref_id")
                    fut = self.pending_acks.pop(ref_id, None) if ref_id else None
                    if fut is not None and not fut.done():
                        fut.set_exception(RuntimeError(f"{frame.get('code')}: {frame.get('message')}"))
        except asyncio.CancelledError:
            pass
        except websockets.ConnectionClosed:
            pass
        finally:
            for fut in self.pending_acks.values():
                if not fut.done():
                    fut.set_exception(RuntimeError("WebSocket closed before ack"))
            self.pending_acks.clear()

    async def send_and_measure(
        self,
        sample_idx: int,
        kind: str,
        target: int,
        size_bytes: int,
    ) -> SampleResult:
        assert self.ws is not None
        msg_id = uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[float, int]] = loop.create_future()
        self.pending_acks[msg_id] = fut

        payload = {
            "type": "send",
            "id": msg_id,
            "kind": kind,
            "target": target,
            "text": _build_payload(sample_idx, size_bytes),
            "ts": int(time.time() * 1000),
        }
        raw = json.dumps(payload, separators=(",", ":"))
        t0 = time.perf_counter()
        try:
            await self.ws.send(raw)
            t1, seq = await asyncio.wait_for(fut, timeout=20.0)
            return SampleResult(
                sample_idx=sample_idx,
                client_idx=self.account.idx,
                msg_id=msg_id,
                seq=seq,
                rtt_ms=(t1 - t0) * 1000.0,
                ok=True,
            )
        except Exception as exc:
            self.pending_acks.pop(msg_id, None)
            return SampleResult(
                sample_idx=sample_idx,
                client_idx=self.account.idx,
                msg_id=msg_id,
                seq=None,
                rtt_ms=None,
                ok=False,
                error=str(exc),
            )

    async def close(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            await asyncio.gather(self._reader_task, return_exceptions=True)
        if self.ws is not None:
            await self.ws.close()


class SseLoadClient:
    """Protocol B (HTTP + SSE + POST) simulated client."""

    def __init__(self, base_url: str, account: ClientAccount) -> None:
        self.base_url = base_url
        self.account = account
        self._stream_http = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(20.0, read=None),
        )
        self._post_http = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(20.0),
        )
        self._stream_cm = None
        self._stream_resp: Optional[httpx.Response] = None
        self._line_iter = None
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._ping_task: Optional[asyncio.Task[None]] = None
        self.delivered_count = 0

    async def _next_sse_event(self) -> Optional[dict]:
        assert self._line_iter is not None
        event_name: Optional[str] = None
        data_lines: list[str] = []
        event_id: Optional[str] = None

        while True:
            try:
                line = await self._line_iter.__anext__()
            except StopAsyncIteration:
                return None

            if line == "":
                if event_name is None and not data_lines:
                    continue
                payload = json.loads("\n".join(data_lines)) if data_lines else {}
                return {"id": event_id, "event": event_name, "data": payload}

            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            val = value.lstrip(" ")
            if field == "event":
                event_name = val
            elif field == "data":
                data_lines.append(val)
            elif field == "id":
                event_id = val

    async def connect(self) -> None:
        query = urlencode({"token": self.account.token, "last_seq": 0})
        self._stream_cm = self._stream_http.stream("GET", f"/sse/events?{query}")
        self._stream_resp = await self._stream_cm.__aenter__()
        if self._stream_resp.status_code != 200:
            body = await self._stream_resp.aread()
            raise RuntimeError(
                f"SSE connect failed ({self._stream_resp.status_code}): {body.decode('utf-8', 'replace')}"
            )

        self._line_iter = self._stream_resp.aiter_lines()
        saw_hello_ok = False
        while True:
            ev = await asyncio.wait_for(self._next_sse_event(), timeout=15.0)
            if ev is None:
                raise RuntimeError("SSE stream closed during handshake")
            if ev["event"] == "hello_ok":
                saw_hello_ok = True
            elif ev["event"] == "sync_done":
                if not saw_hello_ok:
                    raise RuntimeError("SSE received sync_done before hello_ok")
                break
            elif ev["event"] == "error":
                raise RuntimeError(f"SSE handshake error: {ev['data']}")

        self._reader_task = asyncio.create_task(self._reader_loop())
        self._ping_task = asyncio.create_task(self._ping_loop())

    async def _reader_loop(self) -> None:
        try:
            while True:
                ev = await self._next_sse_event()
                if ev is None:
                    break
                if ev["event"] == "deliver":
                    self.delivered_count += 1
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _ping_loop(self) -> None:
        headers = {"Authorization": f"Bearer {self.account.token}"}
        try:
            while True:
                await asyncio.sleep(3.0)
                await self._post_http.post("/sse/ping", headers=headers)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def send_and_measure(
        self,
        sample_idx: int,
        kind: str,
        target: int,
        size_bytes: int,
    ) -> SampleResult:
        msg_id = uuid4().hex
        payload = {
            "type": "send",
            "id": msg_id,
            "kind": kind,
            "target": target,
            "text": _build_payload(sample_idx, size_bytes),
            "ts": int(time.time() * 1000),
        }
        headers = {"Authorization": f"Bearer {self.account.token}"}
        t0 = time.perf_counter()
        try:
            resp = await self._post_http.post("/sse/send", headers=headers, json=payload)
            t1 = time.perf_counter()
            if resp.status_code != 200:
                return SampleResult(
                    sample_idx=sample_idx,
                    client_idx=self.account.idx,
                    msg_id=msg_id,
                    seq=None,
                    rtt_ms=None,
                    ok=False,
                    error=f"HTTP {resp.status_code}: {resp.text}",
                )
            ack = resp.json()
            if ack.get("type") != "ack" or ack.get("id") != msg_id:
                return SampleResult(
                    sample_idx=sample_idx,
                    client_idx=self.account.idx,
                    msg_id=msg_id,
                    seq=None,
                    rtt_ms=None,
                    ok=False,
                    error=f"Unexpected ack payload: {ack}",
                )
            return SampleResult(
                sample_idx=sample_idx,
                client_idx=self.account.idx,
                msg_id=msg_id,
                seq=int(ack["seq"]),
                rtt_ms=(t1 - t0) * 1000.0,
                ok=True,
            )
        except Exception as exc:
            return SampleResult(
                sample_idx=sample_idx,
                client_idx=self.account.idx,
                msg_id=msg_id,
                seq=None,
                rtt_ms=None,
                ok=False,
                error=str(exc),
            )

    async def close(self) -> None:
        for task in (self._ping_task, self._reader_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self._stream_cm is not None:
            await self._stream_cm.__aexit__(None, None, None)
        await self._stream_http.aclose()
        await self._post_http.aclose()


async def run_load_test(
    *,
    url: str,
    protocol: str,
    clients: int,
    size_bytes: int,
    samples: int,
    kind: str,
    label: str,
    output_dir: Path,
) -> dict:
    base_url = url.rstrip("/")
    run_id = uuid4().hex[:8]
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    accounts = await register_and_login_clients(base_url, clients, run_id)
    group_id: Optional[int] = None
    if kind == "group":
        group_id = await create_load_group(base_url, accounts, run_id)

    ws_url = _to_ws_url(base_url)
    load_clients = [
        WsLoadClient(ws_url, acc) if protocol == "ws" else SseLoadClient(base_url, acc)
        for acc in accounts
    ]

    try:
        # Connect all N clients in parallel before starting the timed phase.
        await asyncio.gather(*(c.connect() for c in load_clients))

        # Partition `samples` messages across the N clients round-robin.
        client_work: list[list[int]] = [[] for _ in range(clients)]
        for sample_idx in range(samples):
            client_work[sample_idx % clients].append(sample_idx)

        async def _worker(client_idx: int) -> list[SampleResult]:
            worker_client = load_clients[client_idx]
            target_id = (
                group_id
                if kind == "group" and group_id is not None
                else accounts[(client_idx + 1) % clients].user_id
            )
            worker_results: list[SampleResult] = []
            for s_idx in client_work[client_idx]:
                res = await worker_client.send_and_measure(s_idx, kind, target_id, size_bytes)
                worker_results.append(res)
            return worker_results

        t_start = time.perf_counter()
        nested_results = await asyncio.gather(*(_worker(i) for i in range(clients)))
        t_end = time.perf_counter()

        # Brief drain so in-flight deliver events finish arriving before closing sockets.
        await asyncio.sleep(0.15)
    finally:
        await asyncio.gather(*(c.close() for c in load_clients), return_exceptions=True)

    all_results = sorted(
        (item for sublist in nested_results for item in sublist),
        key=lambda r: r.sample_idx,
    )
    ok_rtts = sorted(r.rtt_ms for r in all_results if r.ok and r.rtt_ms is not None)
    errors = sum(1 for r in all_results if not r.ok)
    delivered_total = sum(c.delivered_count for c in load_clients)
    elapsed_sec = max(t_end - t_start, 1e-9)

    samples_ok = len(ok_rtts)
    min_rtt = ok_rtts[0] if ok_rtts else 0.0
    mean_rtt = statistics.mean(ok_rtts) if ok_rtts else 0.0
    median_rtt = statistics.median(ok_rtts) if ok_rtts else 0.0
    p95_rtt = _percentile(ok_rtts, 95.0) if ok_rtts else 0.0
    max_rtt = ok_rtts[-1] if ok_rtts else 0.0
    msg_per_sec = samples_ok / elapsed_sec
    bytes_per_sec = (samples_ok * size_bytes) / elapsed_sec

    summary_row = {
        "timestamp": timestamp,
        "run_id": run_id,
        "label": label,
        "protocol": protocol,
        "kind": kind,
        "url": base_url,
        "clients": clients,
        "size_bytes": size_bytes,
        "samples_requested": samples,
        "samples_ok": samples_ok,
        "errors": errors,
        "delivered_total": delivered_total,
        "elapsed_sec": round(elapsed_sec, 4),
        "min_rtt_ms": round(min_rtt, 3),
        "mean_rtt_ms": round(mean_rtt, 3),
        "median_rtt_ms": round(median_rtt, 3),
        "p95_rtt_ms": round(p95_rtt, 3),
        "max_rtt_ms": round(max_rtt, 3),
        "throughput_msg_per_sec": round(msg_per_sec, 2),
        "throughput_bytes_per_sec": round(bytes_per_sec, 2),
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    safe_label = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in label)
    label_part = f"{safe_label}_" if safe_label else ""
    samples_path = output_dir / f"samples_{label_part}{protocol}_n{clients}_s{size_bytes}_{run_id}.csv"
    with samples_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=SAMPLE_FIELDS)
        writer.writeheader()
        for r in all_results:
            writer.writerow(
                {
                    "run_id": run_id,
                    "label": label,
                    "protocol": protocol,
                    "kind": kind,
                    "clients": clients,
                    "size_bytes": size_bytes,
                    "sample_idx": r.sample_idx,
                    "client_idx": r.client_idx,
                    "msg_id": r.msg_id,
                    "seq": "" if r.seq is None else r.seq,
                    "rtt_ms": "" if r.rtt_ms is None else round(r.rtt_ms, 3),
                    "ok": r.ok,
                    "error": r.error,
                }
            )

    summary_path = output_dir / SUMMARY_CSV_NAME
    write_header = not summary_path.exists()
    with summary_path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=SUMMARY_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow(summary_row)

    summary_row["samples_csv"] = str(samples_path)
    summary_row["summary_csv"] = str(summary_path)
    return summary_row


def generate_charts(output_dir: Path) -> list[Path]:
    """Generate PNG charts from summary.csv for available experiment series."""
    summary_path = output_dir / SUMMARY_CSV_NAME
    if not summary_path.exists():
        raise FileNotFoundError(f"No summary CSV found at {summary_path}")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    with summary_path.open("r", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return []

    generated: list[Path] = []

    # 1. Metric 1: Protocol Comparison (WS vs SSE)
    proto_rows = [r for r in rows if r["label"].startswith("proto")]
    if not proto_rows:
        # Fallback: pick latest ws and latest sse row
        ws_rows = [r for r in rows if r["protocol"] == "ws"]
        sse_rows = [r for r in rows if r["protocol"] == "sse"]
        if ws_rows and sse_rows:
            proto_rows = [ws_rows[-1], sse_rows[-1]]

    latest_by_proto: dict[str, dict] = {}
    for r in proto_rows:
        latest_by_proto[r["protocol"]] = r

    if "ws" in latest_by_proto and "sse" in latest_by_proto:
        ws_r = latest_by_proto["ws"]
        sse_r = latest_by_proto["sse"]
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9, 4))

        labels = ["WebSocket (A)", "HTTP + SSE (B)"]
        medians = [float(ws_r["median_rtt_ms"]), float(sse_r["median_rtt_ms"])]
        p95s = [float(ws_r["p95_rtt_ms"]), float(sse_r["p95_rtt_ms"])]
        x = [0, 1]
        width = 0.34
        ax1.bar([p - width / 2 for p in x], medians, width, label="Median RTT", color="#2563eb")
        ax1.bar([p + width / 2 for p in x], p95s, width, label="p95 RTT", color="#f59e0b")
        ax1.set_xticks(x)
        ax1.set_xticklabels(labels)
        ax1.set_ylabel("Sender-Side RTT (ms)")
        ax1.set_title("Protocol Latency (Lower is Better)")
        ax1.set_ylim(0, max(p95s) * 1.28)
        ax1.legend(loc="upper left")
        ax1.grid(axis="y", alpha=0.3)

        tputs = [
            float(ws_r["throughput_msg_per_sec"]),
            float(sse_r["throughput_msg_per_sec"]),
        ]
        ax2.bar(labels, tputs, width=0.45, color=["#2563eb", "#10b981"])
        ax2.set_ylabel("Throughput (messages/sec)")
        ax2.set_title("Protocol Throughput (Higher is Better)")
        ax2.grid(axis="y", alpha=0.3)

        fig.suptitle(
            f"Metric 1: Protocol Comparison (N={ws_r['clients']} clients, {ws_r['size_bytes']} B)"
        )
        fig.tight_layout()
        out = output_dir / "metric1_protocol_comparison.png"
        fig.savefig(out, dpi=150)
        plt.close(fig)
        generated.append(out)

    # 2. Metric 2: Scalability (N clients)
    scale_rows = [r for r in rows if r["label"].startswith("scale")]
    if len(scale_rows) >= 2:
        by_proto: dict[str, dict[int, dict]] = {}
        for r in scale_rows:
            by_proto.setdefault(r["protocol"], {})[int(r["clients"])] = r

        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9.5, 4))
        colors = {"ws": "#2563eb", "sse": "#10b981"}
        for proto, by_n in sorted(by_proto.items()):
            ns = sorted(by_n.keys())
            meds = [float(by_n[n]["median_rtt_ms"]) for n in ns]
            p95s = [float(by_n[n]["p95_rtt_ms"]) for n in ns]
            tputs = [float(by_n[n]["throughput_msg_per_sec"]) for n in ns]
            c = colors.get(proto, "#6b7280")
            ax1.plot(ns, meds, marker="o", label=f"{proto.upper()} median", color=c)
            ax1.plot(ns, p95s, marker="s", linestyle="--", label=f"{proto.upper()} p95", color=c, alpha=0.75)
            ax2.plot(ns, tputs, marker="o", label=proto.upper(), color=c)

        ax1.set_xlabel("Concurrent Clients (N)")
        ax1.set_ylabel("Sender-Side RTT (ms)")
        ax1.set_title("Latency vs. Concurrent Clients")
        ax1.legend()
        ax1.grid(alpha=0.3)

        ax2.set_xlabel("Concurrent Clients (N)")
        ax2.set_ylabel("Throughput (messages/sec)")
        ax2.set_title("Throughput vs. Concurrent Clients")
        ax2.legend()
        ax2.grid(alpha=0.3)

        fig.suptitle("Metric 2: Scalability Across Concurrent Clients")
        fig.tight_layout()
        out = output_dir / "metric2_scalability.png"
        fig.savefig(out, dpi=150)
        plt.close(fig)
        generated.append(out)

    # 3. Metric 3: Near vs. Far Wi-Fi
    near_rows = [r for r in rows if "near" in r["label"].lower()]
    far_rows = [r for r in rows if "far" in r["label"].lower()]
    if near_rows and far_rows:
        near_r = near_rows[-1]
        far_r = far_rows[-1]
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9, 4))

        labels = ["Near Wi-Fi", "Far Wi-Fi"]
        medians = [float(near_r["median_rtt_ms"]), float(far_r["median_rtt_ms"])]
        p95s = [float(near_r["p95_rtt_ms"]), float(far_r["p95_rtt_ms"])]
        x = [0, 1]
        width = 0.34
        ax1.bar([p - width / 2 for p in x], medians, width, label="Median RTT", color="#2563eb")
        ax1.bar([p + width / 2 for p in x], p95s, width, label="p95 RTT", color="#ef4444")
        ax1.set_xticks(x)
        ax1.set_xticklabels(labels)
        ax1.set_ylabel("Sender-Side RTT (ms)")
        ax1.set_title("Latency: Near vs. Far Wi-Fi")
        ax1.set_ylim(0, max(p95s) * 1.28)
        ax1.legend(loc="upper left")
        ax1.grid(axis="y", alpha=0.3)

        tputs = [
            float(near_r["throughput_msg_per_sec"]),
            float(far_r["throughput_msg_per_sec"]),
        ]
        ax2.bar(labels, tputs, width=0.45, color=["#10b981", "#f97316"])
        ax2.set_ylabel("Throughput (messages/sec)")
        ax2.set_title("Throughput: Near vs. Far Wi-Fi")
        ax2.grid(axis="y", alpha=0.3)

        fig.suptitle(
            f"Metric 3: Near vs. Far Wi-Fi ({near_r['protocol'].upper()}, N={near_r['clients']})"
        )
        fig.tight_layout()
        out = output_dir / "metric3_wifi_near_far.png"
        fig.savefig(out, dpi=150)
        plt.close(fig)
        generated.append(out)

    return generated


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simulate concurrent chat clients and measure RTT/throughput."
    )
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="Server base HTTP URL")
    parser.add_argument("--protocol", choices=("ws", "sse"), default="ws", help="Protocol to test")
    parser.add_argument("--clients", type=int, default=4, help="Number of concurrent clients (N)")
    parser.add_argument("--size", type=int, default=128, help="Message payload size in bytes (1..2000)")
    parser.add_argument("--samples", type=int, default=20, help="Total timed messages (>= 10 recommended)")
    parser.add_argument("--kind", choices=("dm", "group"), default="dm", help="Message kind (dm or group)")
    parser.add_argument("--label", default="", help="Experiment label stored in CSVs")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_RESULTS_DIR, help="CSV/chart output folder")
    parser.add_argument("--plot", action="store_true", help="Generate PNG charts after the run")
    parser.add_argument("--plot-only", action="store_true", help="Only generate PNG charts from summary.csv")
    args = parser.parse_args(argv)

    if not args.plot_only:
        if args.clients < 1:
            parser.error("--clients must be >= 1")
        if not (1 <= args.size <= 2000):
            parser.error("--size must be between 1 and 2000")
        if args.samples < 1:
            parser.error("--samples must be >= 1")
        if args.kind == "group" and args.clients < 3:
            parser.error("--kind group requires --clients >= 3")
    return args


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)

    if args.plot_only:
        charts = generate_charts(args.output_dir)
        print(f"Generated {len(charts)} chart(s): {[str(c) for c in charts]}")
        return 0

    if args.samples < 10:
        print(f"Warning: --samples={args.samples} is below the rubric minimum of 10.", file=sys.stderr)

    summary = asyncio.run(
        run_load_test(
            url=args.url,
            protocol=args.protocol,
            clients=args.clients,
            size_bytes=args.size,
            samples=args.samples,
            kind=args.kind,
            label=args.label,
            output_dir=args.output_dir,
        )
    )

    print(
        f"[{summary['protocol'].upper()}] label={summary['label'] or '-'} "
        f"N={summary['clients']} size={summary['size_bytes']}B "
        f"ok={summary['samples_ok']}/{summary['samples_requested']} err={summary['errors']} "
        f"delivered={summary['delivered_total']} | "
        f"median={summary['median_rtt_ms']}ms p95={summary['p95_rtt_ms']}ms "
        f"min={summary['min_rtt_ms']}ms max={summary['max_rtt_ms']}ms | "
        f"tput={summary['throughput_msg_per_sec']} msg/s ({summary['throughput_bytes_per_sec']} B/s)"
    )
    print(f"Samples CSV: {summary['samples_csv']}")
    print(f"Summary CSV: {summary['summary_csv']}")

    if args.plot:
        charts = generate_charts(args.output_dir)
        if charts:
            print(f"Charts: {[str(c) for c in charts]}")

    return 0 if summary["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
