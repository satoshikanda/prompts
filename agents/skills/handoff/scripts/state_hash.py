#!/usr/bin/env python3
"""Validate and atomically append canonical continuity checkpoints."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any


TOP_LEVEL_FIELDS = (
    "task_id",
    "checkpoint",
    "outcome",
    "status",
    "file_hashes",
    "decision_ids",
    "open_risks",
    "approval_state",
    "delegation_state",
    "next_action",
)
TASK_STATUSES = {"todo", "doing", "blocked", "review", "done"}
CHECKPOINT_TYPES = {
    "continuity",
    "interruption",
    "ownership_transfer",
    "blocked_transfer",
    "resume_checkpoint",
}
APPROVAL_STATUSES = {
    "none",
    "not_required",
    "required",
    "waiting",
    "approved",
    "rejected",
}
DELEGATION_STATUSES = {
    "none",
    "active",
    "waiting",
    "result_received",
    "integrating",
    "closed",
    "failed",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$", re.ASCII)
STATE_HASH_LINE_RE = re.compile(rb"(?m)^state_hash: ([0-9a-f]{64})$")
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class StateValidationError(ValueError):
    """Raised when a canonical continuity payload is invalid."""


class RecordError(RuntimeError):
    """Raised when the append-only transaction cannot complete safely."""


class GenericArgumentParser(argparse.ArgumentParser):
    """Keep rejected command values out of diagnostics."""

    def error(self, message: str) -> None:
        del message
        self.exit(2, "continuity-record: invalid input\n")


def _require_exact_keys(value: dict[str, Any], expected: tuple[str, ...], label: str) -> None:
    if set(value) != set(expected):
        raise StateValidationError(f"{label} fields mismatch")


def _require_string(value: Any, label: str, *, allow_empty: bool = False) -> str:
    if type(value) is not str:
        raise StateValidationError(f"{label} must be a string")
    normalized = normalize_string(value)
    if not allow_empty and not normalized:
        raise StateValidationError(f"{label} must not be empty")
    return normalized


def normalize_string(value: str) -> str:
    normalized = unicodedata.normalize(
        "NFC", value.replace("\r\n", "\n").replace("\r", "\n")
    )
    normalized = "\n".join(line.rstrip() for line in normalized.split("\n"))
    return normalized.strip()


def _require_task_id(value: Any) -> str:
    if type(value) is not str:
        raise StateValidationError("task_id must be a string")
    if value in {".", ".."} or not TASK_ID_RE.fullmatch(value):
        raise StateValidationError("task_id is invalid")
    return value


def _normalize_string_list(value: Any, label: str) -> list[str]:
    if type(value) is not list:
        raise StateValidationError(f"{label} must be an array")
    return sorted({_require_string(item, f"{label} item") for item in value})


def _normalize_file_hashes(value: Any) -> dict[str, str]:
    if type(value) is not dict:
        raise StateValidationError("file_hashes must be an object")

    normalized: dict[str, str] = {}
    for raw_path, raw_digest in value.items():
        path = _require_string(raw_path, "file_hashes key")
        digest = _require_string(raw_digest, "file_hashes value")
        if not SHA256_RE.fullmatch(digest):
            raise StateValidationError(
                "file_hashes values must be lowercase SHA-256 digests"
            )
        if path in normalized:
            raise StateValidationError(
                "file_hashes contains keys that collide after normalization"
            )
        normalized[path] = digest
    return {path: normalized[path] for path in sorted(normalized)}


def normalize_payload(payload: Any) -> dict[str, Any]:
    if type(payload) is not dict or not all(type(key) is str for key in payload):
        raise StateValidationError("payload must be an object")
    _require_exact_keys(payload, TOP_LEVEL_FIELDS, "payload")

    checkpoint = payload["checkpoint"]
    if type(checkpoint) is not dict:
        raise StateValidationError("checkpoint must be an object")
    _require_exact_keys(checkpoint, ("type", "reason"), "checkpoint")
    checkpoint_type = _require_string(checkpoint["type"], "checkpoint.type")
    checkpoint_reason = _require_string(
        checkpoint["reason"], "checkpoint.reason", allow_empty=True
    )
    if checkpoint_type not in CHECKPOINT_TYPES:
        raise StateValidationError("checkpoint.type is invalid")
    if checkpoint_type == "continuity" and checkpoint_reason:
        raise StateValidationError("continuity checkpoint reason must be empty")
    if checkpoint_type != "continuity" and not checkpoint_reason:
        raise StateValidationError("handoff checkpoint reason must not be empty")

    status_value = _require_string(payload["status"], "status")
    if status_value not in TASK_STATUSES:
        raise StateValidationError("status is invalid")

    approval = payload["approval_state"]
    if type(approval) is not dict:
        raise StateValidationError("approval_state must be an object")
    _require_exact_keys(approval, ("status", "scope_id"), "approval_state")
    approval_status = _require_string(approval["status"], "approval_state.status")
    if approval_status not in APPROVAL_STATUSES:
        raise StateValidationError("approval_state.status is invalid")

    delegation = payload["delegation_state"]
    if type(delegation) is not dict:
        raise StateValidationError("delegation_state must be an object")
    _require_exact_keys(
        delegation, ("status", "token_id", "awaited_result"), "delegation_state"
    )
    delegation_status = _require_string(
        delegation["status"], "delegation_state.status"
    )
    if delegation_status not in DELEGATION_STATUSES:
        raise StateValidationError("delegation_state.status is invalid")

    return {
        "task_id": _require_task_id(payload["task_id"]),
        "checkpoint": {"type": checkpoint_type, "reason": checkpoint_reason},
        "outcome": _require_string(payload["outcome"], "outcome"),
        "status": status_value,
        "file_hashes": _normalize_file_hashes(payload["file_hashes"]),
        "decision_ids": _normalize_string_list(payload["decision_ids"], "decision_ids"),
        "open_risks": _normalize_string_list(payload["open_risks"], "open_risks"),
        "approval_state": {
            "status": approval_status,
            "scope_id": _require_string(
                approval["scope_id"], "approval_state.scope_id", allow_empty=True
            ),
        },
        "delegation_state": {
            "status": delegation_status,
            "token_id": _require_string(
                delegation["token_id"], "delegation_state.token_id", allow_empty=True
            ),
            "awaited_result": _require_string(
                delegation["awaited_result"],
                "delegation_state.awaited_result",
                allow_empty=True,
            ),
        },
        "next_action": _require_string(
            payload["next_action"], "next_action", allow_empty=True
        ),
    }


def canonical_json_and_hash(payload: Any) -> tuple[str, str]:
    canonical_json = json.dumps(
        normalize_payload(payload),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    return canonical_json, hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def _open_or_create_directory(parent_fd: int, name: str) -> int:
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent_fd)
    metadata = os.fstat(descriptor)
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid():
        os.close(descriptor)
        raise RecordError("unsafe directory")
    if stat.S_IMODE(metadata.st_mode) != 0o700:
        os.fchmod(descriptor, 0o700)
    return descriptor


def _open_entries_directory(workspace_root: str, task_id: str) -> tuple[int, Path]:
    safe_task_id = _require_task_id(task_id)
    try:
        workspace = Path(workspace_root).resolve(strict=True)
        workspace_fd = os.open(workspace, DIRECTORY_FLAGS)
        descriptors = [workspace_fd]
        try:
            current_fd = workspace_fd
            for component in (".continuity", "tasks", safe_task_id, "entries"):
                current_fd = _open_or_create_directory(current_fd, component)
                descriptors.append(current_fd)
            entries_fd = descriptors.pop()
            return entries_fd, workspace / ".continuity" / "tasks" / safe_task_id / "entries"
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)
    except (OSError, RuntimeError, ValueError) as error:
        raise RecordError("unsafe continuity destination") from error


def _read_entry(entries_fd: int, name: str) -> bytes:
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=entries_fd)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid():
            raise RecordError("entry is not a regular file")
        if stat.S_IMODE(metadata.st_mode) != 0o600:
            os.fchmod(descriptor, 0o600)
        chunks: list[bytes] = []
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
    finally:
        os.close(descriptor)


def _latest_state(entries_fd: int) -> tuple[str | None, str]:
    names = sorted(name for name in os.listdir(entries_fd) if name.endswith(".md"))
    if not names:
        return None, "none"
    content = _read_entry(entries_fd, names[-1])
    match = STATE_HASH_LINE_RE.search(content)
    if match is not None:
        return match.group(1).decode("ascii"), "canonical_state"
    return hashlib.sha256(content).hexdigest(), "legacy_record"


def _recorded_now() -> datetime:
    return datetime.now().astimezone()


def _record_bytes(
    task_id: str,
    canonical_json: str,
    state_hash: str,
    previous_state_hash: str | None,
    previous_state_kind: str,
    recorded_at: datetime,
) -> bytes:
    previous = previous_state_hash if previous_state_hash is not None else "null"
    body = (
        "---\n"
        f"task_id: {task_id}\n"
        f"state_hash: {state_hash}\n"
        f"previous_state_hash: {previous}\n"
        f"previous_state_kind: {previous_state_kind}\n"
        f"recorded_at: {recorded_at.isoformat()}\n"
        "---\n\n"
        "## canonical_state\n\n"
        "```json\n"
        f"{canonical_json}\n"
        "```\n"
    )
    return body.encode("utf-8")


def _write_all(descriptor: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def _atomic_append(entries_fd: int, filename: str, content: bytes) -> None:
    temporary_name = f".record-{os.getpid()}-{secrets.token_hex(8)}.tmp"
    temporary_created = False
    final_created = False
    try:
        descriptor = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=entries_fd,
        )
        temporary_created = True
        try:
            _write_all(descriptor, content)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.link(
            temporary_name,
            filename,
            src_dir_fd=entries_fd,
            dst_dir_fd=entries_fd,
            follow_symlinks=False,
        )
        final_created = True
        os.unlink(temporary_name, dir_fd=entries_fd)
        temporary_created = False
        os.fsync(entries_fd)
    except BaseException:
        if final_created:
            try:
                os.unlink(filename, dir_fd=entries_fd)
            except FileNotFoundError:
                pass
        raise
    finally:
        if temporary_created:
            try:
                os.unlink(temporary_name, dir_fd=entries_fd)
            except FileNotFoundError:
                pass


def record_state(workspace_root: str, payload: Any) -> dict[str, str]:
    canonical_json, state_hash = canonical_json_and_hash(payload)
    task_id = normalize_payload(payload)["task_id"]
    entries_fd, entries_path = _open_entries_directory(workspace_root, task_id)
    try:
        lock_fd = os.open(
            ".record.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
            0o600,
            dir_fd=entries_fd,
        )
        try:
            lock_metadata = os.fstat(lock_fd)
            if (
                not stat.S_ISREG(lock_metadata.st_mode)
                or lock_metadata.st_uid != os.geteuid()
            ):
                raise RecordError("unsafe continuity lock")
            if stat.S_IMODE(lock_metadata.st_mode) != 0o600:
                os.fchmod(lock_fd, 0o600)
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            previous_state_hash, previous_state_kind = _latest_state(entries_fd)
            if previous_state_kind == "canonical_state" and previous_state_hash == state_hash:
                return {"status": "NO_CHANGE", "state_hash": state_hash}

            recorded_at = _recorded_now()
            filename = (
                recorded_at.strftime("%Y%m%dT%H%M%S%f%z")
                + f"-{state_hash[:12]}.md"
            )
            content = _record_bytes(
                task_id,
                canonical_json,
                state_hash,
                previous_state_hash,
                previous_state_kind,
                recorded_at,
            )
            _atomic_append(entries_fd, filename, content)
            return {
                "status": "WROTE",
                "path": str(entries_path / filename),
                "state_hash": state_hash,
            }
        finally:
            os.close(lock_fd)
    except (OSError, RuntimeError, ValueError) as error:
        raise RecordError("continuity transaction failed") from error
    finally:
        os.close(entries_fd)


def _parse_file_hash(value: str) -> tuple[str, str]:
    path, separator, digest = value.rpartition("=")
    if not separator or not path:
        raise StateValidationError("file hash must use PATH=SHA256")
    return path, digest


def _payload_from_args(args: argparse.Namespace) -> dict[str, Any]:
    file_hashes: dict[str, str] = {}
    for item in args.file_hash:
        path, digest = _parse_file_hash(item)
        if path in file_hashes:
            raise StateValidationError("duplicate file hash path")
        file_hashes[path] = digest
    return {
        "task_id": args.task_id,
        "checkpoint": {"type": args.checkpoint_type, "reason": args.checkpoint_reason},
        "outcome": args.outcome,
        "status": args.status,
        "file_hashes": file_hashes,
        "decision_ids": args.decision_id,
        "open_risks": args.open_risk,
        "approval_state": {
            "status": args.approval_status,
            "scope_id": args.approval_scope_id,
        },
        "delegation_state": {
            "status": args.delegation_status,
            "token_id": args.delegation_token_id,
            "awaited_result": args.delegation_awaited_result,
        },
        "next_action": args.next_action,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = GenericArgumentParser(
        description="Append a canonical continuity checkpoint."
    )
    subparsers = parser.add_subparsers(
        dest="command", required=True, parser_class=GenericArgumentParser
    )
    record = subparsers.add_parser("record", help="validate, deduplicate, and append")
    record.add_argument("workspace_root")
    record.add_argument("task_id")
    record.add_argument("--checkpoint-type", default="continuity")
    record.add_argument("--checkpoint-reason", default="")
    record.add_argument("--outcome", required=True)
    record.add_argument("--status", required=True)
    record.add_argument("--file-hash", action="append", default=[])
    record.add_argument("--decision-id", action="append", default=[])
    record.add_argument("--open-risk", action="append", default=[])
    record.add_argument("--approval-status", default="none")
    record.add_argument("--approval-scope-id", default="")
    record.add_argument("--delegation-status", default="none")
    record.add_argument("--delegation-token-id", default="")
    record.add_argument("--delegation-awaited-result", default="")
    record.add_argument("--next-action", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = record_state(args.workspace_root, _payload_from_args(args))
        print(json.dumps(result, separators=(",", ":"), sort_keys=True))
        return 0
    except StateValidationError:
        print("continuity-record: invalid input", file=sys.stderr)
        return 2
    except RecordError:
        print("continuity-record: transaction blocked", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
