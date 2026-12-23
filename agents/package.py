"""Build an agent-settings ZIP from an explicitly selected local Git commit."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import zipfile

SHARED_SKILLS = (
    "dasshu", "dasshu-ui", "delegation-gate", "file-memory", "handoff",
    "planning", "review-qa", "work-record",
)
CODEX_ONLY = ("synthesis-refinement",)
SKILL_FILE_TYPES = {".md", ".yaml", ".py", ".sh", ".mjs"}
ROLES = ("implementer", "researcher", "reviewer", "tester")
REPO = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(("git", "-C", str(REPO), *args))


def archive(commit, output):
    commit_id = git("rev-parse", "--verify", "--end-of-options", commit + "^{commit}").decode().strip()
    wanted = {
        "agents/AGENTS.md": (".codex/AGENTS.md",),
        "agents/claude/CLAUDE.md": (".claude/CLAUDE.md",),
        "agents/codex/agents/user_perspective.toml": (".codex/agents/user_perspective.toml",),
    }
    for role in ROLES:
        for runtime, ext in (("codex", "toml"), ("claude", "md")):
            name = f"{role}.{ext}"
            wanted[f"agents/{runtime}/agents/{name}"] = (f".{runtime}/agents/{name}",)
    for skill in SHARED_SKILLS + CODEX_ONLY:
        source = f"agents/skills/{skill}/"
        targets = (".codex", ".claude") if skill in SHARED_SKILLS else (".codex",)
        paths = git("ls-tree", "-rz", "--name-only", commit_id, "--", source)
        # Older commits predate both the skill and the rule that requires it.
        if skill in ("dasshu", "dasshu-ui", "planning") and not paths:
            if f"${skill}".encode() not in git("cat-file", "blob", f"{commit_id}:agents/AGENTS.md"):
                continue
        for path in paths.decode().split("\0"):
            if not path:
                continue
            rel = path.removeprefix(source)
            parts = PurePosixPath(rel).parts
            if (not parts or "\\" in rel or ":" in rel
                    or any(part in (".", "..") or part.startswith(".") for part in parts)
                    or PurePosixPath(rel).suffix not in SKILL_FILE_TYPES):
                raise ValueError(f"unsupported skill path: {path}")
            wanted[path] = tuple(f"{t}/skills/{skill}/{rel}" for t in targets)
        if source + "SKILL.md" not in wanted:
            raise ValueError(f"missing {source}SKILL.md")

    entries = {}
    for path, destinations in wanted.items():
        raw = git("ls-tree", "-z", commit_id, "--", path)
        mode, typ, oid = raw.split(b"\t", 1)[0].split() if raw else (b"", b"", b"")
        if typ != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError(f"missing or non-regular file: {path}")
        data = git("cat-file", "blob", oid.decode())
        for destination in destinations:
            entries[destination] = (data, int(mode, 8))
    manifest = {
        "commit": commit_id,
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, (data, _) in sorted(entries.items())},
    }
    entries["MANIFEST.json"] = ((json.dumps(manifest, indent=2) + "\n").encode(), 0o100644)
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as archive_file:
        for name, (data, mode) in sorted(entries.items()):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = mode << 16
            archive_file.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return commit_id, len(entries) - 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit", help="local commit (e.g. HEAD)")
    parser.add_argument("-o", "--output", required=True, type=Path)
    arguments = parser.parse_args()
    version, count = archive(arguments.commit, arguments.output)
    print(f"{version}: {count} files -> {arguments.output}")
