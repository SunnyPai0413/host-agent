"""SQLite WAL multi-resolution history store with non-blocking batched writes."""

import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..aggregation.engine import BucketSample, TIER_SECONDS

VALID_TIERS = frozenset({"1m", "5m", "1h", "1d"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS metric_series (
    series_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    metric       TEXT NOT NULL,
    labels_json  TEXT NOT NULL,
    unit         TEXT NOT NULL,
    aggs_mask    INTEGER NOT NULL,
    persist_tier TEXT NOT NULL,
    UNIQUE(metric, labels_json)
);

CREATE TABLE IF NOT EXISTS samples_1m (
    series_id  INTEGER NOT NULL,
    bucket_ts  INTEGER NOT NULL,
    min_val    REAL,
    max_val    REAL,
    avg_val    REAL,
    sum_val    REAL,
    weight     REAL NOT NULL,
    PRIMARY KEY (series_id, bucket_ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS samples_5m (
    series_id  INTEGER NOT NULL,
    bucket_ts  INTEGER NOT NULL,
    min_val    REAL,
    max_val    REAL,
    avg_val    REAL,
    sum_val    REAL,
    weight     REAL NOT NULL,
    PRIMARY KEY (series_id, bucket_ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS samples_1h (
    series_id  INTEGER NOT NULL,
    bucket_ts  INTEGER NOT NULL,
    min_val    REAL,
    max_val    REAL,
    avg_val    REAL,
    sum_val    REAL,
    weight     REAL NOT NULL,
    PRIMARY KEY (series_id, bucket_ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS samples_1d (
    series_id  INTEGER NOT NULL,
    bucket_ts  INTEGER NOT NULL,
    min_val    REAL,
    max_val    REAL,
    avg_val    REAL,
    sum_val    REAL,
    weight     REAL NOT NULL,
    PRIMARY KEY (series_id, bucket_ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS inventory_snapshots (
    snapshot_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at  INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inv_captured ON inventory_snapshots(captured_at DESC);

CREATE TABLE IF NOT EXISTS events (
    event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           INTEGER NOT NULL,
    category     TEXT NOT NULL,
    severity     TEXT NOT NULL,
    source       TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    message      TEXT NOT NULL,
    details_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_cat_ts ON events(category, ts DESC);

CREATE TABLE IF NOT EXISTS meta_kv (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""


def _norm_labels(labels: Optional[Dict[str, str]]) -> str:
    if not labels:
        return "{}"
    return json.dumps(labels, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class SqliteHistoryStore:
    """Thread-safe SQLite WAL store with separate writer lock and read-only query connections."""

    def __init__(self, db_path: str | Path, *, cache_kb: int = 2048):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_kb = max(512, int(cache_kb))
        self._write_lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._pending_samples: List[BucketSample] = []
        self._series_cache: Dict[Tuple[str, str], int] = {}
        self._conn = self._open_writer()
        self._init_schema()
        self._load_series_cache()

    def _open_writer(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute(f"PRAGMA cache_size = -{self._cache_kb}")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _open_reader(self) -> sqlite3.Connection:
        # 独立只读连接：查询绝不与后台批量写入争抢写锁，也绝不阻塞 DCG API。
        uri = f"file:{self.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA busy_timeout = 3000")
        return conn

    def _init_schema(self) -> None:
        with self._write_lock:
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()

    def _load_series_cache(self) -> None:
        with self._write_lock:
            cur = self._conn.execute("SELECT series_id, metric, labels_json FROM metric_series")
            for row in cur.fetchall():
                self._series_cache[(row["metric"], row["labels_json"])] = int(row["series_id"])

    def close(self) -> None:
        self.flush_queued_samples()
        with self._write_lock:
            self._conn.close()

    def ensure_series(
        self,
        *,
        metric: str,
        labels: Optional[Dict[str, str]],
        unit: str,
        aggs_mask: int,
        persist_tier: str,
    ) -> int:
        if persist_tier not in VALID_TIERS:
            raise ValueError(f"Invalid persist_tier: {persist_tier}")
        ljson = _norm_labels(labels)
        cache_key = (metric, ljson)
        existing = self._series_cache.get(cache_key)
        if existing is not None:
            return existing

        with self._write_lock:
            existing = self._series_cache.get(cache_key)
            if existing is not None:
                return existing
            self._conn.execute(
                """
                INSERT INTO metric_series (metric, labels_json, unit, aggs_mask, persist_tier)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(metric, labels_json) DO UPDATE SET
                    unit = excluded.unit,
                    aggs_mask = excluded.aggs_mask,
                    persist_tier = excluded.persist_tier
                """,
                (metric, ljson, unit, int(aggs_mask), persist_tier),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT series_id FROM metric_series WHERE metric = ? AND labels_json = ?",
                (metric, ljson),
            ).fetchone()
            sid = int(row["series_id"])
            self._series_cache[cache_key] = sid
            return sid

    def enqueue_samples(self, samples: Iterable[BucketSample]) -> None:
        with self._queue_lock:
            self._pending_samples.extend(samples)

    def flush_queued_samples(self) -> int:
        with self._queue_lock:
            if not self._pending_samples:
                return 0
            batch = self._pending_samples
            self._pending_samples = []
        self.write_samples_batch(batch)
        return len(batch)

    def write_samples_batch(self, samples: Sequence[BucketSample]) -> None:
        if not samples:
            return
        by_tier: Dict[str, List[Tuple]] = {}
        for s in samples:
            if s.tier not in VALID_TIERS:
                raise ValueError(f"Invalid tier: {s.tier}")
            by_tier.setdefault(s.tier, []).append(
                (s.series_id, int(s.bucket_ts), s.min_val, s.max_val, s.avg_val, s.sum_val, float(s.weight))
            )

        with self._write_lock:
            with self._conn:
                for tier, rows in by_tier.items():
                    table = f"samples_{tier}"
                    self._conn.executemany(
                        f"""
                        INSERT INTO {table} (series_id, bucket_ts, min_val, max_val, avg_val, sum_val, weight)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(series_id, bucket_ts) DO UPDATE SET
                            min_val = excluded.min_val,
                            max_val = excluded.max_val,
                            avg_val = excluded.avg_val,
                            sum_val = excluded.sum_val,
                            weight = excluded.weight
                        """,
                        rows,
                    )

    def get_meta(self, key: str) -> Optional[str]:
        with self._write_lock:
            row = self._conn.execute("SELECT v FROM meta_kv WHERE k = ?", (key,)).fetchone()
            return str(row["v"]) if row is not None else None

    def set_meta(self, key: str, value: str) -> None:
        with self._write_lock:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO meta_kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (key, str(value)),
                )

    def min_bucket_ts(self, tier: str, allowed_origin_tiers: Sequence[str]) -> Optional[int]:
        if tier not in VALID_TIERS or not allowed_origin_tiers:
            return None
        placeholders = ",".join("?" for _ in allowed_origin_tiers)
        table = f"samples_{tier}"
        with self._write_lock:
            row = self._conn.execute(
                f"""
                SELECT MIN(s.bucket_ts) AS min_ts
                FROM {table} s
                JOIN metric_series m ON m.series_id = s.series_id
                WHERE m.persist_tier IN ({placeholders})
                """,
                tuple(allowed_origin_tiers),
            ).fetchone()
            if row is None or row["min_ts"] is None:
                return None
            return int(row["min_ts"])

    def list_series_by_origin_tiers(self, origin_tiers: Sequence[str]) -> Dict[int, Dict[str, Any]]:
        if not origin_tiers:
            return {}
        placeholders = ",".join("?" for _ in origin_tiers)
        with self._write_lock:
            rows = self._conn.execute(
                f"""
                SELECT series_id, metric, labels_json, unit, aggs_mask, persist_tier
                FROM metric_series
                WHERE persist_tier IN ({placeholders})
                """,
                tuple(origin_tiers),
            ).fetchall()
        return {
            int(r["series_id"]): {
                "metric": r["metric"],
                "labels": json.loads(r["labels_json"]),
                "unit": r["unit"],
                "aggs_mask": int(r["aggs_mask"]),
                "persist_tier": r["persist_tier"],
            }
            for r in rows
        }

    def read_tier_window(
        self,
        tier: str,
        *,
        start_ts: int,
        end_ts: int,
        series_ids: Sequence[int],
    ) -> Dict[int, List[BucketSample]]:
        if tier not in VALID_TIERS or not series_ids:
            return {}
        table = f"samples_{tier}"
        placeholders = ",".join("?" for _ in series_ids)
        with self._write_lock:
            rows = self._conn.execute(
                f"""
                SELECT series_id, bucket_ts, min_val, max_val, avg_val, sum_val, weight
                FROM {table}
                WHERE series_id IN ({placeholders}) AND bucket_ts >= ? AND bucket_ts < ?
                ORDER BY series_id, bucket_ts
                """,
                (*series_ids, int(start_ts), int(end_ts)),
            ).fetchall()
        grouped: Dict[int, List[BucketSample]] = {}
        for r in rows:
            sid = int(r["series_id"])
            grouped.setdefault(sid, []).append(
                BucketSample(
                    series_id=sid,
                    tier=tier,
                    bucket_ts=int(r["bucket_ts"]),
                    min_val=r["min_val"],
                    max_val=r["max_val"],
                    avg_val=r["avg_val"],
                    sum_val=r["sum_val"],
                    weight=float(r["weight"]),
                )
            )
        return grouped

    def prune_tier(self, tier: str, before_ts: int) -> int:
        if tier not in VALID_TIERS:
            raise ValueError(f"Invalid tier: {tier}")
        table = f"samples_{tier}"
        with self._write_lock:
            with self._conn:
                cur = self._conn.execute(f"DELETE FROM {table} WHERE bucket_ts < ?", (int(before_ts),))
                return cur.rowcount

    def incremental_vacuum(self, pages: int = 64) -> None:
        with self._write_lock:
            self._conn.execute(f"PRAGMA incremental_vacuum({int(pages)})")

    # ---- Inventory snapshots (only write when content hash changes) ----

    def save_inventory_if_changed(
        self,
        payload: Dict[str, Any],
        *,
        captured_at: Optional[int] = None,
    ) -> Tuple[bool, str, List[str]]:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        content_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        ts = int(captured_at if captured_at is not None else time.time())

        with self._write_lock:
            latest = self._conn.execute(
                "SELECT content_hash, payload_json FROM inventory_snapshots ORDER BY snapshot_id DESC LIMIT 1"
            ).fetchone()
            if latest is not None and latest["content_hash"] == content_hash:
                return False, content_hash, []

            prev_payload = json.loads(latest["payload_json"]) if latest is not None else None
            diff_summary = _compute_inventory_diff(prev_payload, payload)
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO inventory_snapshots (captured_at, content_hash, summary_json, payload_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        ts,
                        content_hash,
                        json.dumps(diff_summary, ensure_ascii=False),
                        canonical,
                    ),
                )
            return True, content_hash, diff_summary

    def get_latest_inventory(self) -> Optional[Dict[str, Any]]:
        conn = self._open_reader()
        try:
            row = conn.execute(
                """
                SELECT snapshot_id, captured_at, content_hash, summary_json, payload_json
                FROM inventory_snapshots
                ORDER BY snapshot_id DESC LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            return {
                "snapshot_id": int(row["snapshot_id"]),
                "captured_at": int(row["captured_at"]),
                "content_hash": row["content_hash"],
                "changes": json.loads(row["summary_json"]),
                "inventory": json.loads(row["payload_json"]),
            }
        finally:
            conn.close()

    def list_inventory_snapshots(self) -> List[Dict[str, Any]]:
        """Read all inventory snapshots (read-only) for historical disk attribution."""
        conn = self._open_reader()
        try:
            rows = conn.execute(
                """
                SELECT snapshot_id, captured_at, content_hash, payload_json
                FROM inventory_snapshots
                ORDER BY captured_at ASC, snapshot_id ASC
                """
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"])
                except (TypeError, ValueError):
                    continue
                if not isinstance(payload, dict):
                    continue
                out.append({
                    "snapshot_id": int(r["snapshot_id"]),
                    "captured_at": int(r["captured_at"]),
                    "content_hash": r["content_hash"],
                    "inventory": payload,
                })
            return out
        finally:
            conn.close()

    def list_inventory_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        conn = self._open_reader()
        try:
            rows = conn.execute(
                """
                SELECT snapshot_id, captured_at, content_hash, summary_json
                FROM inventory_snapshots
                ORDER BY snapshot_id DESC LIMIT ?
                """,
                (max(1, min(100, int(limit))),),
            ).fetchall()
            return [
                {
                    "snapshot_id": int(r["snapshot_id"]),
                    "captured_at": int(r["captured_at"]),
                    "content_hash": r["content_hash"],
                    "changes": json.loads(r["summary_json"]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    # ---- Events ----

    def record_event(
        self,
        *,
        category: str,
        severity: str,
        source: str,
        event_type: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
        ts: Optional[int] = None,
    ) -> int:
        now = int(ts if ts is not None else time.time())
        djson = json.dumps(details or {}, sort_keys=True, ensure_ascii=False)
        with self._write_lock:
            with self._conn:
                cur = self._conn.execute(
                    """
                    INSERT INTO events (ts, category, severity, source, event_type, message, details_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (now, category, severity, source, event_type, message, djson),
                )
                return int(cur.lastrowid)

    def query_events(
        self,
        *,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        since: Optional[int] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if category:
            clauses.append("category = ?")
            params.append(category)
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        if since is not None:
            clauses.append("ts >= ?")
            params.append(int(since))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))

        conn = self._open_reader()
        try:
            rows = conn.execute(
                f"""
                SELECT event_id, ts, category, severity, source, event_type, message, details_json
                FROM events
                {where}
                ORDER BY ts DESC, event_id DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            return [
                {
                    "event_id": int(r["event_id"]),
                    "ts": int(r["ts"]),
                    "category": r["category"],
                    "severity": r["severity"],
                    "source": r["source"],
                    "event_type": r["event_type"],
                    "message": r["message"],
                    "details": json.loads(r["details_json"]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    # ---- Read-only queries for API ----

    def list_all_series(self) -> List[Dict[str, Any]]:
        conn = self._open_reader()
        try:
            rows = conn.execute(
                """
                SELECT series_id, metric, labels_json, unit, aggs_mask, persist_tier
                FROM metric_series
                ORDER BY metric, labels_json
                """
            ).fetchall()
            return [
                {
                    "series_id": int(r["series_id"]),
                    "metric": r["metric"],
                    "labels": json.loads(r["labels_json"]),
                    "unit": r["unit"],
                    "aggs_mask": int(r["aggs_mask"]),
                    "persist_tier": r["persist_tier"],
                }
                for r in rows
            ]
        finally:
            conn.close()

    def query_columnar(
        self,
        *,
        metrics: Sequence[str],
        start_ts: int,
        end_ts: int,
        resolution: str,
        aggs: Sequence[str],
    ) -> Dict[str, Any]:
        """Query persisted samples in compact columnar JSON with shared timestamps."""
        if resolution not in VALID_TIERS:
            raise ValueError(f"Invalid resolution: {resolution}")
        if not metrics:
            return {"resolution": resolution, "timestamps": [], "series": {}}

        conn = self._open_reader()
        try:
            # 匹配 metric 名称或 "metric|{...}" 精确键
            all_series = conn.execute(
                "SELECT series_id, metric, labels_json, unit, aggs_mask, persist_tier FROM metric_series"
            ).fetchall()

            wanted_set = set(metrics)
            matched = []
            for r in all_series:
                ljson = r["labels_json"]
                full_key = r["metric"] if ljson == "{}" else f"{r['metric']}|{ljson}"
                if r["metric"] in wanted_set or full_key in wanted_set:
                    matched.append((r, full_key))

            if not matched:
                return {"resolution": resolution, "timestamps": [], "series": {}}

            # 对于低频持久化指标（如 persist_tier='5m'/'1h'/'1d'）请求比其自身更细的精度时，
            # 遵循「低频数据不补高精度记录」：直接按请求表查，若无则回退至其自身所在精度层并标注 actual_tier。
            tier_order = ["1m", "5m", "1h", "1d"]
            req_idx = tier_order.index(resolution)

            all_timestamps = set()
            raw_data: Dict[str, Tuple[Any, str, Dict[int, Dict[str, Optional[float]]]]] = {}

            for r, full_key in matched:
                origin_idx = tier_order.index(r["persist_tier"])
                actual_tier = resolution if req_idx >= origin_idx else r["persist_tier"]
                # 1m 序列只存在 1m/1h/1d，请求 5m 时不可用 5m 表，改查 1m（或由上层路由决定）
                if r["persist_tier"] == "1m" and actual_tier == "5m":
                    actual_tier = "1m"

                table = f"samples_{actual_tier}"
                rows = conn.execute(
                    f"""
                    SELECT bucket_ts, min_val, max_val, avg_val, sum_val
                    FROM {table}
                    WHERE series_id = ? AND bucket_ts >= ? AND bucket_ts <= ?
                    ORDER BY bucket_ts
                    """,
                    (int(r["series_id"]), int(start_ts), int(end_ts)),
                ).fetchall()
                by_ts: Dict[int, Dict[str, Optional[float]]] = {}
                for row in rows:
                    bts = int(row["bucket_ts"])
                    all_timestamps.add(bts)
                    by_ts[bts] = {
                        "min": row["min_val"],
                        "max": row["max_val"],
                        "avg": row["avg_val"],
                        "sum": row["sum_val"],
                    }
                raw_data[full_key] = (r, actual_tier, by_ts)

            sorted_ts = sorted(all_timestamps)
            valid_aggs = [a for a in aggs if a in ("min", "max", "avg", "sum")]
            if not valid_aggs:
                valid_aggs = ["avg"]

            series_out: Dict[str, Any] = {}
            for full_key, (r, actual_tier, by_ts) in raw_data.items():
                entry: Dict[str, Any] = {
                    "metric": r["metric"],
                    "labels": json.loads(r["labels_json"]),
                    "unit": r["unit"],
                    "tier": actual_tier,
                }
                for agg_name in valid_aggs:
                    entry[agg_name] = [
                        by_ts[t][agg_name] if t in by_ts else None
                        for t in sorted_ts
                    ]
                series_out[full_key] = entry

            return {
                "resolution": resolution,
                "step_sec": TIER_SECONDS[resolution],
                "timestamps": sorted_ts,
                "series": series_out,
            }
        finally:
            conn.close()

    def db_size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            if p.exists():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total


def _compute_inventory_diff(prev: Optional[Dict[str, Any]], curr: Dict[str, Any]) -> List[str]:
    if prev is None:
        return ["initial_snapshot"]
    changes: List[str] = []
    all_keys = sorted(set(prev.keys()) | set(curr.keys()))
    for k in all_keys:
        if prev.get(k) != curr.get(k):
            changes.append(f"changed:{k}")
    return changes
