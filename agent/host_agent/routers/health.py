"""Health and capability discovery endpoint."""

from datetime import datetime, timezone

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get("/health")
def get_health(request: Request) -> dict:
    config = request.app.state.config
    capabilities = []
    if config.monitoring.enable:
        capabilities.append("monitor")
    if config.dcg.enable:
        capabilities.append("dcg")
    return {
        "status": "ok",
        "hostname": config.hostname,
        "dcg_enabled": config.dcg.enable,
        "monitoring_enabled": config.monitoring.enable,
        "host_class": config.monitoring.host_class,
        "profiles": list(config.monitoring.profiles),
        "capabilities": capabilities,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
