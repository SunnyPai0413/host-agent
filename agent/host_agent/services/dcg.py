"""Optional DCG allow-once CLI wrapper using privilege isolation."""

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from ..config import DcgConfig

FULL_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class DcgError(Exception):
    """Base DCG service error."""


class DcgValidationError(DcgError):
    """Invalid input parameter (maps to HTTP 400)."""


class DcgNotFoundError(DcgError):
    """Target full_hash not found in expected queue (maps to HTTP 404)."""


class DcgNotEnabledError(DcgError):
    """DCG approval queue is disabled on this host (maps to HTTP 404)."""


class DcgCommandError(DcgError):
    """DCG CLI invocation failed (maps to HTTP 502)."""


def validate_full_hash(full_hash: str) -> str:
    value = full_hash.strip().lower()
    if not FULL_HASH_RE.fullmatch(value):
        raise DcgValidationError("full_hash must be a 64-character lowercase hex digest")
    return value


class DcgService:
    """Interact exclusively with dcg allow-once CLI; never edit state files directly."""

    def __init__(self, config: DcgConfig):
        self.config = config

    def _dcg_env(self) -> dict[str, str]:
        state = Path(self.config.state_dir)
        return {
            "PATH": self.config.coreutils_path,
            "HOME": str(state),
            "XDG_CONFIG_HOME": str(state),
            "DCG_CONFIG": self.config.config_file,
            "DCG_PENDING_EXCEPTIONS_PATH": str(state / "pending_exceptions.jsonl"),
            "DCG_ALLOW_ONCE_PATH": str(state / "allow_once.jsonl"),
            "DCG_FAIL_CLOSED": "1",
            "DCG_NO_UPDATE_CHECK": "1",
            "DCG_NO_SELF_HEAL": "1",
            "DCG_NO_COLOR": "1",
        }

    def _run_dcg(self, args: list[str]) -> dict[str, Any]:
        env_map = self._dcg_env()
        if self.config.user and os.geteuid() == 0:
            env_pairs = [f"{k}={v}" for k, v in env_map.items()]
            cmd = [
                self.config.runuser_bin,
                "-u",
                self.config.user,
                "--",
                self.config.env_bin,
                "-i",
                *env_pairs,
                self.config.bin,
                "allow-once",
                *args,
            ]
            run_env = None
        else:
            cmd = [self.config.bin, "allow-once", *args]
            run_env = env_map

        try:
            proc = subprocess.run(
                cmd,
                text=True,
                capture_output=True,
                env=run_env,
                timeout=15,
            )
        except OSError as exc:
            raise DcgCommandError(f"Failed to invoke dcg CLI: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise DcgCommandError("dcg CLI timed out") from exc

        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
            raise DcgCommandError(detail)

        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise DcgCommandError(f"Invalid JSON from dcg CLI: {exc}") from exc

    def list_queue(self) -> dict[str, list[dict[str, Any]]]:
        if not self.config.enable:
            return {"pending": [], "active": []}

        raw = self._run_dcg(["list", "--json", "--show-raw"])
        pending_entries = []
        for entry in (raw.get("pending") or {}).get("entries") or []:
            pending_entries.append({
                "full_hash": entry.get("full_hash", ""),
                "short_code": entry.get("short_code", ""),
                "command": entry.get("command", ""),
                "cwd": entry.get("cwd", ""),
                "reason": entry.get("reason", ""),
                "source": entry.get("source", ""),
                "created_at": entry.get("created_at", ""),
                "expires_at": entry.get("expires_at", ""),
                "single_use": True,
            })

        active_entries = []
        for entry in (raw.get("allow_once") or {}).get("entries") or []:
            active_entries.append({
                "full_hash": entry.get("source_full_hash", ""),
                "short_code": entry.get("source_short_code", ""),
                "command": entry.get("command", ""),
                "scope_kind": entry.get("scope_kind", ""),
                "scope_path": entry.get("scope_path", ""),
                "reason": entry.get("reason", ""),
                "created_at": entry.get("created_at", ""),
                "expires_at": entry.get("expires_at", ""),
                "single_use": bool(entry.get("single_use", True)),
            })

        return {"pending": pending_entries, "active": active_entries}

    def approve(self, full_hash: str) -> dict[str, Any]:
        if not self.config.enable:
            raise DcgNotEnabledError("DCG approval queue is not enabled on this host")
        target = validate_full_hash(full_hash)
        queue = self.list_queue()
        match = next((e for e in queue["pending"] if e["full_hash"] == target), None)
        if match is None:
            raise DcgNotFoundError(f"Pending entry not found for hash {target}")

        result = self._run_dcg([
            "--single-use",
            "--show-raw",
            "--yes",
            "--json",
            "--hash",
            target,
            match["short_code"],
        ])
        return {
            "status": "approved",
            "full_hash": target,
            "short_code": match["short_code"],
            "single_use": bool(result.get("single_use", True)),
            "command": result.get("command", match["command"]),
            "expires_at": result.get("expires_at", ""),
        }

    def reject_pending(self, full_hash: str) -> dict[str, Any]:
        if not self.config.enable:
            raise DcgNotEnabledError("DCG approval queue is not enabled on this host")
        target = validate_full_hash(full_hash)
        queue = self.list_queue()
        match = next((e for e in queue["pending"] if e["full_hash"] == target), None)
        if match is None:
            raise DcgNotFoundError(f"Pending entry not found for hash {target}")

        result = self._run_dcg(["revoke", target, "--yes", "--json"])
        removed = int((result.get("pending") or {}).get("removed", 0))
        return {"status": "rejected", "full_hash": target, "removed": removed}

    def revoke_active(self, full_hash: str) -> dict[str, Any]:
        if not self.config.enable:
            raise DcgNotEnabledError("DCG approval queue is not enabled on this host")
        target = validate_full_hash(full_hash)
        queue = self.list_queue()
        match = next((e for e in queue["active"] if e["full_hash"] == target), None)
        if match is None:
            raise DcgNotFoundError(f"Active allow-once entry not found for hash {target}")

        result = self._run_dcg(["revoke", target, "--yes", "--json"])
        removed = int((result.get("allow_once") or {}).get("removed", 0))
        return {"status": "revoked", "full_hash": target, "removed": removed}
