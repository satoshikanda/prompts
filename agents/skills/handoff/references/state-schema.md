# Canonical continuity transaction schema

This file defines the safe command fields, canonical payload, normalization, and append transaction implemented by `../scripts/state_hash.py`.

## Canonical payload

The helper constructs exactly these fields in this order:

```json
{
  "task_id": "TASK-ID",
  "checkpoint": {
    "type": "continuity|interruption|ownership_transfer|blocked_transfer|resume_checkpoint",
    "reason": "empty for continuity; required concise reason for handoff types"
  },
  "outcome": "concise observable result",
  "status": "todo|doing|blocked|review|done",
  "file_hashes": {"safe/path": "lowercase-sha256"},
  "decision_ids": ["stable-decision-id"],
  "open_risks": ["stable-risk-id"],
  "approval_state": {
    "status": "none|not_required|required|waiting|approved|rejected",
    "scope_id": "stable-scope-id-or-empty"
  },
  "delegation_state": {
    "status": "none|active|waiting|result_received|integrating|closed|failed",
    "token_id": "stable-token-id-or-empty",
    "awaited_result": "stable-result-id-or-empty"
  },
  "next_action": "one concrete action or empty string"
}
```

`checkpoint.type` and `checkpoint.reason` participate in canonical hashing, so an ownership transfer with a different reason is not deduplicated as an ordinary state checkpoint. Use `continuity` with an empty reason for normal material checkpoints. Handoff types require a non-empty reason.

`task_id` must match ASCII `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`; `.` and `..` are invalid. Do not normalize or repair invalid identifiers.

Include delegation state when relevant to the handoff. Unissued planned or spawn-pending states map to `none`.

## Command

Invoke the helper once. Empty/repeated options may be omitted:

On WSL/Linux, use `python3` directly. On native Windows, when the project uses an existing WSL-backed continuity store, use `scripts/record_wsl.ps1` with the workspace root, task ID, and the same options.

```text
python3 <installed-skill-dir>/scripts/state_hash.py record WORKSPACE_ROOT TASK_ID \
  --checkpoint-type ownership_transfer --checkpoint-reason REASON \
  --outcome OUTCOME --status STATUS \
  [--file-hash PATH=SHA256]... \
  [--decision-id ID]... [--open-risk ID]... \
  [--approval-status STATUS] [--approval-scope-id ID] \
  [--delegation-status STATUS] [--delegation-token-id ID] \
  [--delegation-awaited-result ID] [--next-action ACTION]
```

Choose the checkpoint type and reason for this handoff. All argument values are persisted canonical data. Screen them before invocation and keep excluded data off the command line.

The helper creates the continuity path and performs the append. After `WROTE`, read the returned record to confirm its contents. A `NO_CHANGE` result means the helper matched the latest existing entry.

## Normalization and hash

The helper applies Unicode NFC and LF normalization, trims scalar edge/trailing-line whitespace, sorts file-hash keys, sorts and deduplicates decision/risk IDs, emits compact UTF-8 JSON without ASCII escaping, and computes one lowercase SHA-256 over those canonical bytes.

The digest is a deterministic deduplication and filename key only. It is not a signature, MAC, or tamper-proof record.

## Transaction and record

The helper validates and canonicalizes before continuity filesystem mutation. It opens each fixed path component without following symlinks, requires current-user ownership, tightens current-user-owned continuity directories/files to private mode, creates missing private directories, takes an exclusive per-task lock, and compares only the latest entry.

- Equal latest hash: return `NO_CHANGE`; create no entry.
- Legacy latest without `state_hash`: hash its exact raw bytes inside the same transaction and append one bridge record with `previous_state_kind: legacy_record`; later calls use normal canonical comparison.
- Different or absent latest hash: write and fsync a private temporary inode, atomically link it to a non-overwriting final name, fsync the directory, and return `WROTE`.
- Collision, unsafe owner/path, partial write, or other failure: remove any new temporary/final name when possible, return a generic error, and never overwrite a prior entry. Retrying the same command is safe and reconciles a crash-visible complete final entry through normal deduplication.

A transition A → B → A writes three edges because only the latest hash is compared.

Final names are sortable timestamps with microseconds plus the first 12 hash characters:

```text
YYYYMMDDTHHMMSSffffff+ZZZZ-<hash12>.md
```

Each immutable Markdown record contains task ID, current and previous state hashes, recorded time, and the exact canonical JSON. Older records are never modified.

Existing canonical entries remain comparable through their `state_hash` metadata. A pre-canonical legacy latest file is never rewritten; the next material checkpoint bridges it once by recording its raw SHA-256 as `previous_state_hash`.

## Privacy

Exclude secrets, credentials, environment values, personal or customer data, internal URLs, raw prompts, non-public operational details, and secret-bearing paths. The helper validates structure and path safety; semantic privacy screening remains the caller's responsibility.
