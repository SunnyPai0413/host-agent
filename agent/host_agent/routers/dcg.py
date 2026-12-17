"""Optional DCG one-time approval queue API routes."""

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from ..services.dcg import (
    DcgCommandError,
    DcgNotEnabledError,
    DcgNotFoundError,
    DcgValidationError,
)

router = APIRouter(prefix="/api/v1/dcg", tags=["dcg"])


def _handle_dcg_error(exc: Exception) -> HTTPException:
    if isinstance(exc, DcgValidationError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, (DcgNotFoundError, DcgNotEnabledError)):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, DcgCommandError):
        return HTTPException(status_code=502, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


def _service(request: Request):
    svc = getattr(request.app.state, "dcg_service", None)
    if svc is None or not request.app.state.config.dcg.enable:
        raise HTTPException(status_code=404, detail="DCG approval queue is not enabled on this host")
    return svc


@router.get("/queue")
def get_queue(request: Request) -> dict:
    config = request.app.state.config
    service = _service(request)
    try:
        queue = service.list_queue()
    except Exception as exc:
        raise _handle_dcg_error(exc) from exc
    return {
        "hostname": config.hostname,
        "dcg_enabled": True,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "pending": queue["pending"],
        "active": queue["active"],
    }


@router.post("/pending/{full_hash}/approve")
def approve_pending(full_hash: str, request: Request) -> dict:
    service = _service(request)
    try:
        return service.approve(full_hash)
    except Exception as exc:
        raise _handle_dcg_error(exc) from exc


@router.post("/pending/{full_hash}/reject")
def reject_pending(full_hash: str, request: Request) -> dict:
    service = _service(request)
    try:
        return service.reject_pending(full_hash)
    except Exception as exc:
        raise _handle_dcg_error(exc) from exc


@router.post("/active/{full_hash}/revoke")
def revoke_active(full_hash: str, request: Request) -> dict:
    service = _service(request)
    try:
        return service.revoke_active(full_hash)
    except Exception as exc:
        raise _handle_dcg_error(exc) from exc
