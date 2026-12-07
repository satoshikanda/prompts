from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


SKILL_DIR = Path(__file__).resolve().parents[1]
HELPER_PATH = SKILL_DIR / "scripts" / "state_hash.py"
SPEC = importlib.util.spec_from_file_location("continuity_state_hash", HELPER_PATH)
assert SPEC is not None and SPEC.loader is not None
state_hash = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(state_hash)


def valid_payload() -> dict[str, object]:
    return {
        "task_id": "TASK-e",
        "checkpoint": {"type": "continuity", "reason": ""},
        "outcome": "UI routing is verified e\u0301",
        "status": "review",
        "file_hashes": {"z.txt": "f" * 64, "a.txt": "0" * 64},
        "decision_ids": ["decision-b", "decision-a", "decision-a"],
        "open_risks": ["risk-b", "risk-a"],
        "approval_state": {"status": "not_required", "scope_id": ""},
        "delegation_state": {
            "status": "closed",
            "token_id": "writer-b",
            "awaited_result": "",
        },
        "next_action": "",
    }


def record_command(workspace: Path, payload: dict[str, object]) -> list[str]:
    checkpoint = payload["checkpoint"]
    approval = payload["approval_state"]
    delegation = payload["delegation_state"]
    assert isinstance(checkpoint, dict)
    assert isinstance(approval, dict)
    assert isinstance(delegation, dict)
    command = [
        sys.executable,
        str(HELPER_PATH),
        "record",
        str(workspace),
        str(payload["task_id"]),
        "--checkpoint-type",
        str(checkpoint["type"]),
        "--checkpoint-reason",
        str(checkpoint["reason"]),
        "--outcome",
        str(payload["outcome"]),
        "--status",
        str(payload["status"]),
        "--approval-status",
        str(approval["status"]),
        "--approval-scope-id",
        str(approval["scope_id"]),
        "--delegation-status",
        str(delegation["status"]),
        "--delegation-token-id",
        str(delegation["token_id"]),
        "--delegation-awaited-result",
        str(delegation["awaited_result"]),
        "--next-action",
        str(payload["next_action"]),
    ]
    file_hashes = payload["file_hashes"]
    assert isinstance(file_hashes, dict)
    for path, digest in file_hashes.items():
        command.extend(("--file-hash", f"{path}={digest}"))
    for decision_id in payload["decision_ids"]:
        command.extend(("--decision-id", str(decision_id)))
    for risk in payload["open_risks"]:
        command.extend(("--open-risk", str(risk)))
    return command


def run_record(workspace: Path, payload: dict[str, object]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        record_command(workspace, payload),
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )


class CanonicalStateTests(unittest.TestCase):
    def test_normalization_is_stable_and_handoff_reason_participates_in_hash(self) -> None:
        payload = valid_payload()
        canonical, digest = state_hash.canonical_json_and_hash(payload)
        decoded = json.loads(canonical)
        self.assertEqual(list(decoded), list(state_hash.TOP_LEVEL_FIELDS))
        self.assertEqual(decoded["outcome"], "UI routing is verified é")
        self.assertEqual(list(decoded["file_hashes"]), ["a.txt", "z.txt"])
        self.assertEqual(decoded["decision_ids"], ["decision-a", "decision-b"])

        handoff = valid_payload()
        handoff["checkpoint"] = {
            "type": "ownership_transfer",
            "reason": "review ownership moved to agent-b",
        }
        _, handoff_digest = state_hash.canonical_json_and_hash(handoff)
        self.assertNotEqual(handoff_digest, digest)

        changed_reason = valid_payload()
        changed_reason["checkpoint"] = {
            "type": "ownership_transfer",
            "reason": "review ownership moved to agent-c",
        }
        _, changed_reason_digest = state_hash.canonical_json_and_hash(changed_reason)
        self.assertNotEqual(changed_reason_digest, handoff_digest)

    def test_checkpoint_reason_contract_is_enforced(self) -> None:
        continuity_with_reason = valid_payload()
        continuity_with_reason["checkpoint"] = {
            "type": "continuity",
            "reason": "must be empty",
        }
        with self.assertRaises(state_hash.StateValidationError):
            state_hash.canonical_json_and_hash(continuity_with_reason)

        handoff_without_reason = valid_payload()
        handoff_without_reason["checkpoint"] = {
            "type": "ownership_transfer",
            "reason": "",
        }
        with self.assertRaises(state_hash.StateValidationError):
            state_hash.canonical_json_and_hash(handoff_without_reason)


class RecordTransactionTests(unittest.TestCase):
    def test_initial_write_and_no_change_retry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            first = run_record(workspace, valid_payload())
            retry = run_record(workspace, valid_payload())

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(retry.returncode, 0, retry.stderr)
            first_result = json.loads(first.stdout)
            retry_result = json.loads(retry.stdout)
            self.assertEqual(set(first_result), {"status", "path", "state_hash"})
            self.assertEqual(set(retry_result), {"status", "state_hash"})
            self.assertEqual(first_result["status"], "WROTE")
            self.assertEqual(retry_result["status"], "NO_CHANGE")
            self.assertEqual(first_result["state_hash"], retry_result["state_hash"])
            self.assertNotIn("canonical_state", first.stdout)
            entries = list(workspace.rglob("*.md"))
            self.assertEqual(len(entries), 1)
            self.assertEqual(stat.S_IMODE(entries[0].stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(entries[0].parent.stat().st_mode), 0o700)

    def test_a_b_a_appends_each_edge(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            state_a = valid_payload()
            state_b = valid_payload()
            state_b["status"] = "done"

            results = [
                json.loads(run_record(workspace, state).stdout)
                for state in (state_a, state_b, state_a)
            ]
            self.assertEqual([result["status"] for result in results], ["WROTE"] * 3)
            self.assertEqual(results[0]["state_hash"], results[2]["state_hash"])
            self.assertNotEqual(results[0]["state_hash"], results[1]["state_hash"])
            self.assertEqual(len(list(workspace.rglob("*.md"))), 3)

    def test_legacy_latest_is_bridged_once_then_uses_normal_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            entries = workspace / ".continuity" / "tasks" / "TASK-e" / "entries"
            entries.mkdir(parents=True)
            legacy = entries / "20260101T000000+0000.md"
            legacy.write_text("legacy checkpoint\n", encoding="utf-8")
            legacy_hash = state_hash.hashlib.sha256(legacy.read_bytes()).hexdigest()

            bridge = run_record(workspace, valid_payload())
            retry = run_record(workspace, valid_payload())

            self.assertEqual(json.loads(bridge.stdout)["status"], "WROTE")
            self.assertEqual(json.loads(retry.stdout)["status"], "NO_CHANGE")
            canonical = sorted(entries.glob("*.md"))[-1].read_text(encoding="utf-8")
            self.assertIn(f"previous_state_hash: {legacy_hash}", canonical)
            self.assertIn("previous_state_kind: legacy_record", canonical)
            self.assertEqual(len(list(entries.glob("*.md"))), 2)
            self.assertEqual(stat.S_IMODE(entries.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(legacy.stat().st_mode), 0o600)

    def test_concurrent_identical_calls_write_once_and_leave_complete_record(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            processes = [
                subprocess.Popen(
                    record_command(workspace, valid_payload()),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                )
                for _ in range(8)
            ]
            completed = [process.communicate(timeout=20) for process in processes]
            self.assertTrue(all(process.returncode == 0 for process in processes), completed)
            results = [json.loads(stdout) for stdout, _ in completed]
            self.assertEqual(sum(result["status"] == "WROTE" for result in results), 1)
            self.assertEqual(sum(result["status"] == "NO_CHANGE" for result in results), 7)
            entries = list(workspace.rglob("*.md"))
            self.assertEqual(len(entries), 1)
            body = entries[0].read_text(encoding="utf-8")
            self.assertTrue(body.endswith("\n```\n"))
            self.assertEqual(body.count("## canonical_state"), 1)

    def test_existing_symlink_at_each_component_is_blocked(self) -> None:
        for placement in (".continuity", "tasks", "task", "entries"):
            with self.subTest(placement=placement), tempfile.TemporaryDirectory() as temp_dir:
                temp = Path(temp_dir)
                workspace = temp / "workspace"
                outside = temp / "outside"
                workspace.mkdir()
                outside.mkdir()
                sentinel = outside / "sentinel"
                sentinel.write_text("preserve", encoding="utf-8")
                continuity = workspace / ".continuity"
                tasks = continuity / "tasks"
                task = tasks / "TASK-e"
                entries = task / "entries"
                if placement == ".continuity":
                    continuity.symlink_to(outside, target_is_directory=True)
                elif placement == "tasks":
                    continuity.mkdir()
                    tasks.symlink_to(outside, target_is_directory=True)
                elif placement == "task":
                    tasks.mkdir(parents=True)
                    task.symlink_to(outside, target_is_directory=True)
                else:
                    task.mkdir(parents=True)
                    entries.symlink_to(outside, target_is_directory=True)

                result = run_record(workspace, valid_payload())
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "continuity-record: transaction blocked\n")
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve")
                self.assertEqual(sorted(outside.iterdir()), [sentinel])

    def test_filename_collision_never_overwrites_existing_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            fixed = datetime(2026, 7, 25, 12, 0, tzinfo=timezone.utc)
            first_hash = "a" * 64
            second_hash = "a" * 12 + "b" * 52
            with mock.patch.object(state_hash, "_recorded_now", return_value=fixed):
                with mock.patch.object(
                    state_hash,
                    "canonical_json_and_hash",
                    return_value=("{}", first_hash),
                ):
                    state_hash.record_state(str(workspace), valid_payload())
                entry = next(workspace.rglob("*.md"))
                before = entry.read_bytes()
                with mock.patch.object(
                    state_hash,
                    "canonical_json_and_hash",
                    return_value=("{\"changed\":true}", second_hash),
                ):
                    with self.assertRaises(state_hash.RecordError):
                        state_hash.record_state(str(workspace), valid_payload())
                self.assertEqual(entry.read_bytes(), before)
                self.assertEqual(len(list(workspace.rglob("*.md"))), 1)

    def test_failed_write_leaves_no_partial_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            with mock.patch.object(state_hash, "_write_all", side_effect=OSError("fail")):
                with self.assertRaises(state_hash.RecordError):
                    state_hash.record_state(str(workspace), valid_payload())
            self.assertEqual(list(workspace.rglob("*.md")), [])
            self.assertEqual(list(workspace.rglob("*.tmp")), [])

    def test_directory_fsync_failure_removes_new_final_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            real_fsync = os.fsync

            def fail_directory_fsync(descriptor: int) -> None:
                if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                    raise OSError("directory fsync failed")
                real_fsync(descriptor)

            with mock.patch.object(state_hash.os, "fsync", side_effect=fail_directory_fsync):
                with self.assertRaises(state_hash.RecordError):
                    state_hash.record_state(str(workspace), valid_payload())
            self.assertEqual(list(workspace.rglob("*.md")), [])
            self.assertEqual(list(workspace.rglob("*.tmp")), [])

    def test_owned_broad_directories_are_tightened_before_append(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            components = [
                workspace / ".continuity",
                workspace / ".continuity" / "tasks",
                workspace / ".continuity" / "tasks" / "TASK-e",
                workspace / ".continuity" / "tasks" / "TASK-e" / "entries",
            ]
            for component in components:
                component.mkdir(exist_ok=True)
                component.chmod(0o777)

            result = run_record(workspace, valid_payload())

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(all(stat.S_IMODE(path.stat().st_mode) == 0o700 for path in components))

    def test_invalid_task_id_is_rejected_without_echo_or_task_path_access(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            payload = valid_payload()
            payload["task_id"] = "../DO-NOT-ECHO"
            result = run_record(workspace, payload)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, "continuity-record: invalid input\n")
            self.assertNotIn("DO-NOT-ECHO", result.stderr)
            self.assertFalse((workspace / ".continuity").exists())

    def test_invalid_enum_is_generic_and_workspace_path_with_spaces_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir) / "workspace with spaces"
            workspace.mkdir()
            payload = valid_payload()
            first = run_record(workspace, payload)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(json.loads(first.stdout)["status"], "WROTE")

            command = record_command(workspace, payload)
            command[command.index("--status") + 1] = "DO-NOT-ECHO"
            invalid = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertEqual(invalid.returncode, 2)
            self.assertEqual(invalid.stdout, "")
            self.assertEqual(invalid.stderr, "continuity-record: invalid input\n")
            self.assertNotIn("DO-NOT-ECHO", invalid.stderr)


if __name__ == "__main__":
    unittest.main()
