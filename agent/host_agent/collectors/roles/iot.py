"""IoT role collector: optional CUPS printers, print jobs, USB peripherals, and declared device paths."""

from pathlib import Path
import time
from typing import Dict, Optional, Set, Tuple

from ..base import CollectorContext, run_readonly_cmd
from .desktop import scan_usb_devices


class IotCollector:
    """Low-resource IoT node collector."""

    def __init__(self):
        self._last_printers: Dict[str, str] = {}
        self._seen_completed_jobs: Optional[Set[str]] = None
        self._last_usb: Optional[Set[Tuple[str, str, str]]] = None

    def _device_status(self, ctx: CollectorContext) -> Dict[str, bool]:
        paths = ctx.config.monitoring.integrations.get("device_paths") or []
        return {str(p): Path(str(p)).exists() for p in paths}

    def collect_cups(self, ctx: CollectorContext) -> None:
        if not ctx.config.monitoring.integrations.get("cups"):
            return
        lpstat = ctx.tool("lpstat")
        if not lpstat:
            return
        now = time.time()
        rc, out, _ = run_readonly_cmd([lpstat, "-p"], timeout=3.0)
        if rc != 0:
            ctx.patch_current("iot", {"cups_available": False, "ts": int(now)})
            return

        printers: Dict[str, str] = {}
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("printer "):
                parts = s.split(None, 2)
                if len(parts) >= 3:
                    printers[parts[1]] = parts[2]

        for pname, status_txt in printers.items():
            prev = self._last_printers.get(pname)
            if prev is not None and prev != status_txt:
                sev = "error" if "disabled" in status_txt.lower() else "info"
                ctx.store.record_event(
                    category="print",
                    severity=sev,
                    source=f"cups:{pname}",
                    event_type="printer_state_change",
                    message=f"Printer {pname} state changed: {status_txt}",
                    details={"printer": pname, "prev": prev, "status": status_txt},
                    ts=int(now),
                )
            self._last_printers[pname] = status_txt

        rc_j, out_j, _ = run_readonly_cmd([lpstat, "-W", "completed", "-o"], timeout=3.0)
        if rc_j == 0:
            completed = {line.split()[0] for line in out_j.splitlines() if line.strip()}
            if self._seen_completed_jobs is not None:
                for job_id in sorted(completed - self._seen_completed_jobs):
                    ctx.store.record_event(
                        category="print",
                        severity="info",
                        source="cups",
                        event_type="print_job_completed",
                        message=f"Print job completed: {job_id}",
                        details={"job_id": job_id},
                        ts=int(now),
                    )
            self._seen_completed_jobs = completed

        ctx.patch_current("iot", {
            "cups_available": True,
            "printers": printers,
            "devices": self._device_status(ctx),
            "ts": int(now),
        })

    def collect_usb(self, ctx: CollectorContext) -> None:
        now = time.time()
        usb_now = scan_usb_devices(Path("/sys"))
        if self._last_usb is not None and usb_now != self._last_usb:
            for vid, pid, prod in sorted(usb_now - self._last_usb):
                ctx.store.record_event(
                    category="device",
                    severity="info",
                    source=f"usb:{vid}:{pid}",
                    event_type="usb_connected",
                    message=f"USB device connected: {prod} ({vid}:{pid})",
                    details={"vendor_id": vid, "product_id": pid, "product": prod},
                    ts=int(now),
                )
            for vid, pid, prod in sorted(self._last_usb - usb_now):
                ctx.store.record_event(
                    category="device",
                    severity="warn",
                    source=f"usb:{vid}:{pid}",
                    event_type="usb_disconnected",
                    message=f"USB device disconnected: {prod} ({vid}:{pid})",
                    details={"vendor_id": vid, "product_id": pid, "product": prod},
                    ts=int(now),
                )
        self._last_usb = usb_now
        ctx.patch_current("iot", {
            "usb_count": len(usb_now),
            "devices": self._device_status(ctx),
            "ts": int(now),
        })
