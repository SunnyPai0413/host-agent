"""Clean generic read-only monitoring, history (columnar JSON), inventory, services, and events API."""

from datetime import datetime, timezone
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query, Request

from ..aggregation.specs import get_metric_spec
from ..collectors.disk_identity import build_disk_temp_filter

router = APIRouter(prefix="/api/v1", tags=["monitor"])


def _get_runtime(request: Request):
    rt = getattr(request.app.state, "monitor_runtime", None)
    if rt is None or not request.app.state.config.monitoring.enable:
        raise HTTPException(status_code=404, detail="Monitoring is not enabled on this host")
    return rt


def _auto_resolution(span_sec: int) -> str:
    if span_sec <= 1800:
        return "raw"
    if span_sec <= 86400:
        return "1m"
    if span_sec <= 30 * 86400:
        return "1h"
    return "1d"


@router.get("/summary")
def get_summary(request: Request) -> Dict[str, Any]:
    rt = _get_runtime(request)
    dcg_service = getattr(request.app.state, "dcg_service", None)
    return rt.build_summary(dcg_service=dcg_service)


@router.get("/current")
def get_current(request: Request) -> Dict[str, Any]:
    rt = _get_runtime(request)
    return {
        "hostname": rt.config.hostname,
        "host_class": rt.mcfg.host_class,
        "profiles": list(rt.mcfg.profiles),
        "current": rt.ctx.snapshot_current(),
        "ts": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/series")
def list_series(request: Request) -> Dict[str, Any]:
    rt = _get_runtime(request)
    persisted_all = rt.store.list_all_series()
    ring_all = rt.ring.list_series()
    if any(
        s.get("metric") == "disk.temp_c"
        for s in [*persisted_all, *ring_all]
        if isinstance(s, dict)
    ):
        flt = build_disk_temp_filter(rt)
        persisted = [
            s for s in persisted_all
            if not flt.series_is_virtual(s.get("metric"), s.get("labels") or {})
        ]
        ring = [
            s for s in ring_all
            if not flt.series_is_virtual(s.get("metric"), s.get("labels") or {})
        ]
    else:
        persisted = persisted_all
        ring = ring_all
    return {
        "hostname": rt.config.hostname,
        "persisted": persisted,
        "ring": ring,
        "configured_metrics": rt.mcfg.metrics,
    }


@router.get("/metrics")
def query_metrics(
    request: Request,
    metrics: str = Query(..., description="Comma-separated metric names or metric|{labels} keys"),
    start: Optional[int] = Query(None, description="Start UTC Unix timestamp (seconds)"),
    end: Optional[int] = Query(None, description="End UTC Unix timestamp (seconds)"),
    resolution: str = Query("auto", description="auto | raw | 1m | 5m | 1h | 1d"),
    aggs: str = Query("avg,max", description="Comma-separated aggregations: min,max,avg,sum"),
) -> Dict[str, Any]:
    rt = _get_runtime(request)
    now = int(time.time())
    end_ts = int(end) if end is not None else now
    start_ts = int(start) if start is not None else (end_ts - 1800)
    if start_ts > end_ts:
        raise HTTPException(status_code=400, detail="start must be <= end")

    metric_list = [m.strip() for m in metrics.split(",") if m.strip()]
    if not metric_list:
        raise HTTPException(status_code=400, detail="at least one metric is required")
    if len(metric_list) > 64:
        raise HTTPException(status_code=400, detail="too many metrics requested (max 64)")

    if resolution == "auto":
        eff_res = _auto_resolution(end_ts - start_ts)
    elif resolution in ("raw", "1m", "5m", "1h", "1d"):
        eff_res = resolution
    else:
        raise HTTPException(status_code=400, detail=f"invalid resolution: {resolution}")

    if eff_res == "raw":
        matched = rt.ring.query_matching(metric_list, start_ts, end_ts)
        if any(
            key == "disk.temp_c" or key.startswith("disk.temp_c|")
            for key in matched
        ):
            matched = build_disk_temp_filter(rt).filter_raw_matched(matched)
        all_ts = sorted({t for pts in matched.values() for t, _ in pts})
        series_out: Dict[str, Any] = {}
        for key, pts in matched.items():
            by_ts = {t: v for t, v in pts}
            metric_name = key.split("|", 1)[0]
            spec = get_metric_spec(metric_name)
            series_out[key] = {
                "metric": metric_name,
                "unit": spec.unit,
                "tier": "raw",
                "val": [by_ts.get(t) for t in all_ts],
            }
        return {
            "hostname": rt.config.hostname,
            "resolution": "raw",
            "timestamps": all_ts,
            "series": series_out,
        }

    agg_list = [a.strip().lower() for a in aggs.split(",") if a.strip()]
    result = rt.store.query_columnar(
        metrics=metric_list,
        start_ts=start_ts,
        end_ts=end_ts,
        resolution=eff_res,
        aggs=agg_list,
    )
    result_series = result.get("series") if isinstance(result, dict) else None
    if isinstance(result_series, dict) and any(
        isinstance(entry, dict) and entry.get("metric") == "disk.temp_c"
        for entry in result_series.values()
    ):
        result = build_disk_temp_filter(rt).filter_columnar_result(result)
    return {
        "hostname": rt.config.hostname,
        **result,
    }


@router.get("/inventory")
def get_inventory(
    request: Request,
    history: bool = Query(False, description="Include historical change summaries"),
) -> Dict[str, Any]:
    rt = _get_runtime(request)
    latest = rt.store.get_latest_inventory()
    resp: Dict[str, Any] = {
        "hostname": rt.config.hostname,
        "latest": latest,
    }
    if history:
        resp["history"] = rt.store.list_inventory_history(limit=20)
    return resp


@router.get("/services")
def get_services(
    request: Request,
    include_resources: bool = Query(False, description="On-demand cgroup CPU/memory/IO read"),
) -> Dict[str, Any]:
    rt = _get_runtime(request)
    return rt.build_services_detail(include_resources=include_resources)


@router.get("/events")
def get_events(
    request: Request,
    category: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    since: Optional[int] = Query(None),
    limit: int = Query(100, ge=1, le=500),
) -> Dict[str, Any]:
    rt = _get_runtime(request)
    items = rt.store.query_events(category=category, severity=severity, since=since, limit=limit)
    return {
        "hostname": rt.config.hostname,
        "count": len(items),
        "events": items,
    }
