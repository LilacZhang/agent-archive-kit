#!/usr/bin/env python3
"""Manifest-driven shared agent memory validation and archive transactions.

This module is copied into target repositories as scripts/agent_archive_runtime.py.
It intentionally uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator


ALLOWED_THEORY_STATES = {
    "OPEN",
    "SUPPORTED",
    "REFUTED",
    "CONDITIONAL",
    "SUPERSEDED",
}


class ArchiveError(RuntimeError):
    """Raised when the repository archive contract is violated."""


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def now_iso() -> str:
    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        raise ArchiveError("MEMORY.md is missing YAML frontmatter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ArchiveError("MEMORY.md frontmatter is not closed")
    metadata: dict[str, str] = {}
    for raw in text[4:end].splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        key, separator, value = raw.partition(":")
        if not separator:
            raise ArchiveError(f"invalid frontmatter line: {raw}")
        metadata[key.strip()] = value.strip().strip('"')
    return metadata, text[end + 5 :]


def render_frontmatter(metadata: dict[str, str], body: str) -> str:
    order = (
        "archive_revision",
        "updated_at",
        "updated_by",
        "base_commit",
        "active_codename",
    )
    lines = ["---"]
    for key in order:
        value = metadata.get(key)
        if not value:
            raise ArchiveError(f"missing MEMORY frontmatter field: {key}")
        lines.append(f"{key}: {value}")
    lines.extend(("---", "", body.lstrip("\n")))
    return "\n".join(lines).rstrip() + "\n"


def parse_archive_log(text: str) -> tuple[int, list[int]]:
    current = re.search(r"^current_revision:\s*(\d+)\s*$", text, re.MULTILINE)
    if not current:
        raise ArchiveError("archive-log.yaml has no current_revision")
    revisions = [
        int(item)
        for item in re.findall(r"^\s{2}- revision:\s*(\d+)\s*$", text, re.MULTILINE)
    ]
    return int(current.group(1)), revisions


def append_archive_entry(
    text: str,
    revision: int,
    agent: str,
    base_commit: str,
    codename: str,
    summary: str,
) -> str:
    updated = re.sub(
        r"^current_revision:\s*\d+\s*$",
        f"current_revision: {revision}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    safe_summary = summary.replace('"', "'").replace("\n", " ").strip()
    entry = (
        f"  - revision: {revision}\n"
        f'    updated_at: "{now_iso()}"\n'
        f"    updated_by: {agent}\n"
        f"    base_commit: {base_commit}\n"
        f"    codename: {codename}\n"
        f'    summary: "{safe_summary}"\n'
    )
    return updated.rstrip() + "\n" + entry


class RepositoryLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def __enter__(self) -> "RepositoryLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+", encoding="utf-8")
        if os.name == "nt":
            import msvcrt

            self.handle.seek(0)
            self.handle.write("0")
            self.handle.flush()
            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *_: object) -> None:
        assert self.handle is not None
        if os.name == "nt":
            import msvcrt

            self.handle.seek(0)
            msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        self.handle.close()


class ArchiveProject:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.agent_dir = self.root / "docs" / "agent"
        self.memory_dir = self.agent_dir / "memory"
        self.memory = self.memory_dir / "MEMORY.md"
        self.active_context = self.memory_dir / "active-context.md"
        self.decisions = self.memory_dir / "decisions.md"
        self.theory = self.memory_dir / "theory-ledger.md"
        self.archive_log = self.agent_dir / "archive-log.yaml"
        protocol_path = self.agent_dir / "protocol.json"
        if not protocol_path.is_file():
            raise ArchiveError(
                f"missing protocol: {protocol_path.relative_to(self.root)}"
            )
        self.protocol = json.loads(read_text(protocol_path))
        self.lock_path = self._git_path("agent-archive.lock")
        self.journal_path = self._git_path("agent-archive-transaction.json")

    def git(
        self, *arguments: str, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *arguments],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=check,
        )

    def _git_path(self, name: str) -> Path:
        result = subprocess.run(
            ["git", "rev-parse", "--git-path", name],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=True,
        )
        path = Path(result.stdout.strip())
        return path if path.is_absolute() else self.root / path

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        with RepositoryLock(self.lock_path):
            self._recover_transaction()
            yield

    def _recover_transaction(self) -> None:
        if not self.journal_path.is_file():
            return
        journal = json.loads(read_text(self.journal_path))
        old_memory = journal["old_memory"]
        old_log = journal["old_log"]
        new_memory = journal["new_memory"]
        new_log = journal["new_log"]
        current_memory = read_text(self.memory)
        current_log = read_text(self.archive_log)
        allowed_memory = {old_memory, new_memory}
        allowed_log = {old_log, new_log}
        if current_memory not in allowed_memory or current_log not in allowed_log:
            raise ArchiveError(
                "unfinished archive transaction conflicts with external edits; "
                f"inspect {self.journal_path}"
            )
        try:
            atomic_write(self.memory, new_memory)
            atomic_write(self.archive_log, new_log)
            errors, _ = self._validate()
            if errors:
                raise ArchiveError("; ".join(errors))
        except BaseException:
            atomic_write(self.memory, old_memory)
            atomic_write(self.archive_log, old_log)
            raise
        self.journal_path.unlink(missing_ok=True)

    def _validate(self) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        required = [self.root / path for path in self.protocol["required_files"]]
        for path in required:
            if not path.is_file():
                errors.append(f"missing required file: {path.relative_to(self.root)}")
        if errors:
            return sorted(set(errors)), warnings

        memory_text = read_text(self.memory)
        try:
            metadata, memory_body = parse_frontmatter(memory_text)
            memory_revision = int(metadata.get("archive_revision", ""))
            current_revision, revisions = parse_archive_log(read_text(self.archive_log))
            if memory_revision != current_revision:
                errors.append(
                    "revision mismatch: "
                    f"MEMORY={memory_revision}, archive-log={current_revision}"
                )
            expected_revisions = list(range(1, current_revision + 1))
            if revisions != expected_revisions:
                errors.append(
                    f"archive revisions are not contiguous: {revisions!r}, "
                    f"expected {expected_revisions!r}"
                )
            for field in (
                "updated_at",
                "updated_by",
                "base_commit",
                "active_codename",
            ):
                if not metadata.get(field):
                    errors.append(f"MEMORY frontmatter missing {field}")
            try:
                dt.datetime.fromisoformat(metadata["updated_at"])
            except (KeyError, ValueError):
                errors.append("MEMORY updated_at is not an ISO-8601 timestamp")
            base_commit = metadata.get("base_commit", "")
            if base_commit:
                result = self.git(
                    "cat-file", "-e", f"{base_commit}^{{commit}}", check=False
                )
                if result.returncode != 0:
                    errors.append(f"MEMORY base_commit does not exist: {base_commit}")
        except (ArchiveError, ValueError) as exc:
            errors.append(str(exc))
            memory_body = ""
            metadata = {}

        limits = self.protocol["limits"]
        memory_lines = len(memory_text.splitlines())
        context_lines = len(read_text(self.active_context).splitlines())
        if memory_lines > limits["memory_lines"]:
            errors.append(
                f"MEMORY.md exceeds {limits['memory_lines']} lines: {memory_lines}"
            )
        if context_lines > limits["active_context_lines"]:
            errors.append(
                "active-context.md exceeds "
                f"{limits['active_context_lines']} lines: {context_lines}"
            )

        sections = list(re.finditer(r"^## (.+?)\s*$", memory_body, re.MULTILINE))
        if not sections or sections[0].group(1) != "NOW":
            errors.append("MEMORY.md NOW must be the first level-2 section")
        now_match = re.search(
            r"^## NOW\s*$([\s\S]*?)(?=^## |\Z)", memory_body, re.MULTILINE
        )
        if now_match:
            bullets = re.findall(r"^- ", now_match.group(1), re.MULTILINE)
            if not 1 <= len(bullets) <= limits["now_bullets"]:
                errors.append(
                    f"MEMORY NOW must contain 1-{limits['now_bullets']} bullets: "
                    f"{len(bullets)}"
                )

        context_text = read_text(self.active_context)
        current_positions = [
            match.start()
            for match in re.finditer(r"^## Current(?:\s|$)", context_text, re.MULTILINE)
        ]
        previous_positions = [
            match.start()
            for match in re.finditer(
                r"^## Previous(?:\s|$)", context_text, re.MULTILINE
            )
        ]
        if (
            len(current_positions) != 1
            or len(previous_positions) != 1
            or current_positions[0] > previous_positions[0]
        ):
            errors.append(
                "active-context.md must contain one Current then one Previous section"
            )

        decision_ids = [
            int(item)
            for item in re.findall(
                r"^- \*\*D-(\d{3})\*\*", read_text(self.decisions), re.MULTILINE
            )
        ]
        if len(decision_ids) != len(set(decision_ids)):
            errors.append("duplicate Decision definitions")
        if decision_ids != sorted(decision_ids, reverse=True):
            errors.append("Decision definitions must be newest-first and monotonic")

        if self.protocol.get("theory_enabled"):
            theory_text = read_text(self.theory)
            theory_ids = re.findall(r"^\| ([HTC]-\d{3}) \|", theory_text, re.MULTILINE)
            if len(theory_ids) != len(set(theory_ids)):
                errors.append("duplicate Theory ledger IDs")
            invalid_states = []
            for line in theory_text.splitlines():
                match = re.match(r"^\| ([HTC]-\d{3}) \|.*?\| ([A-Z]+) \|", line)
                if match and match.group(2) not in ALLOWED_THEORY_STATES:
                    invalid_states.append(f"{match.group(1)}={match.group(2)}")
            if invalid_states:
                errors.append(f"invalid Theory states: {', '.join(invalid_states)}")

        for markdown in self.agent_dir.rglob("*.md"):
            text = read_text(markdown)
            if re.search(r"`/(?:home|root)/", text):
                errors.append(
                    f"absolute user path in {markdown.relative_to(self.root)}"
                )
            for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
                target = target.split("#", 1)[0]
                if not target or "://" in target or target.startswith("#"):
                    continue
                if not re.search(r"(?:^|/)[^/]+\.[A-Za-z0-9]+$", target):
                    continue
                if not (markdown.parent / target).resolve().exists():
                    warnings.append(
                        "broken markdown link: "
                        f"{markdown.relative_to(self.root)} -> {target}"
                    )

        versions: dict[str, set[str]] = {}
        for workflow in self.protocol["workflows"]:
            name = workflow["name"]
            found_versions = set()
            for relative in workflow["versioned_files"]:
                path = self.root / relative
                if not path.is_file():
                    errors.append(f"missing workflow adapter: {relative}")
                    continue
                match = re.search(
                    r"^workflow_version:\s*(\d+)\s*$",
                    read_text(path),
                    re.MULTILINE,
                )
                if not match:
                    errors.append(f"missing workflow_version: {relative}")
                else:
                    found_versions.add(match.group(1))
            versions[name] = found_versions
            if found_versions != {str(workflow["version"])}:
                errors.append(
                    f"workflow version drift for {name}: {sorted(found_versions)}"
                )

        codename = metadata.get("active_codename", "")
        if self.protocol["profile"] == "research" and codename:
            plan = self.root / "docs" / "plans" / f"{codename}.md"
            if not plan.is_file():
                errors.append(
                    f"active research plan is missing: {plan.relative_to(self.root)}"
                )
        return sorted(set(errors)), sorted(set(warnings))

    def validate(self) -> tuple[list[str], list[str]]:
        with self.locked():
            return self._validate()

    def status_payload(self) -> dict[str, object]:
        with self.locked():
            metadata, body = parse_frontmatter(read_text(self.memory))
            now_match = re.search(
                r"^## NOW\s*$([\s\S]*?)(?=^## |\Z)", body, re.MULTILINE
            )
            now_lines = []
            if now_match:
                now_lines = [
                    line[2:]
                    for line in now_match.group(1).splitlines()
                    if line.startswith("- ")
                ]
            payload: dict[str, object] = {
                "archive_revision": int(metadata["archive_revision"]),
                "updated_at": metadata["updated_at"],
                "updated_by": metadata["updated_by"],
                "base_commit": metadata["base_commit"],
                "active_codename": metadata["active_codename"],
                "profile": self.protocol["profile"],
                "now": now_lines,
            }
            if self.protocol.get("theory_enabled"):
                open_theory = []
                for line in read_text(self.theory).splitlines():
                    match = re.match(
                        r"^\| ([HTC]-\d{3}) \| (.*?) \| "
                        r"(OPEN|CONDITIONAL) \|",
                        line,
                    )
                    if match:
                        open_theory.append(
                            {
                                "id": match.group(1),
                                "claim": match.group(2),
                                "status": match.group(3),
                            }
                        )
                payload["open_theory"] = open_theory
            return payload

    def archive(
        self,
        *,
        agent: str,
        expected_revision: int,
        summary: str,
        commit: bool,
    ) -> int:
        with self.locked():
            errors, warnings = self._validate()
            for warning in warnings:
                print(f"WARNING: {warning}")
            if errors:
                raise ArchiveError(
                    "validation failed before archive: " + "; ".join(errors)
                )
            current, _ = parse_archive_log(read_text(self.archive_log))
            if expected_revision != current:
                raise ArchiveError(
                    f"revision conflict: expected {expected_revision}, "
                    f"current {current}; reload and merge"
                )
            if commit:
                user_name = self.git(
                    "config", "--get", "user.name", check=False
                ).stdout.strip()
                user_email = self.git(
                    "config", "--get", "user.email", check=False
                ).stdout.strip()
                if not user_name or not user_email:
                    raise ArchiveError(
                        "--commit requires repository git user.name and user.email"
                    )

            old_memory = read_text(self.memory)
            old_log = read_text(self.archive_log)
            metadata, body = parse_frontmatter(old_memory)
            new_revision = current + 1
            base_commit = self.git("rev-parse", "HEAD").stdout.strip()
            metadata.update(
                archive_revision=str(new_revision),
                updated_at=now_iso(),
                updated_by=agent,
                base_commit=base_commit,
            )
            new_memory = render_frontmatter(metadata, body)
            new_log = append_archive_entry(
                old_log,
                new_revision,
                agent,
                base_commit,
                metadata["active_codename"],
                summary,
            )
            journal = {
                "old_memory": old_memory,
                "old_log": old_log,
                "new_memory": new_memory,
                "new_log": new_log,
            }
            atomic_write(
                self.journal_path,
                json.dumps(journal, ensure_ascii=False, indent=2) + "\n",
            )
            atomic_write(self.memory, new_memory)
            if os.environ.get("AGENT_ARCHIVE_FAILPOINT") == "after-memory":
                os._exit(86)
            atomic_write(self.archive_log, new_log)
            if os.environ.get("AGENT_ARCHIVE_FAILPOINT") == "after-log":
                os._exit(87)
            post_errors, _ = self._validate()
            if post_errors:
                atomic_write(self.memory, old_memory)
                atomic_write(self.archive_log, old_log)
                self.journal_path.unlink(missing_ok=True)
                raise ArchiveError(
                    "validation failed after archive: " + "; ".join(post_errors)
                )
            self.journal_path.unlink(missing_ok=True)
            if commit:
                self._archive_commit(new_revision, metadata["active_codename"])
            return new_revision

    def _archive_commit(self, revision: int, codename: str) -> None:
        allowed = self.protocol["commit_paths"]
        status = self.git(
            "status", "--porcelain", "--", *allowed, check=True
        ).stdout.splitlines()
        candidates = []
        for line in status:
            path = line[3:]
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            if path:
                candidates.append(path)
        candidates = sorted(set(candidates))
        if not candidates:
            raise ArchiveError("no archive files changed; refusing empty commit")
        self.git("add", "--", *candidates)
        result = self.git(
            "commit",
            "--only",
            "-m",
            f"chore(agent): archive r{revision:03d} {codename}",
            "--",
            *candidates,
            check=False,
        )
        if result.returncode != 0:
            raise ArchiveError(
                "archive updated but checkpoint commit failed: "
                + (result.stderr.strip() or result.stdout.strip())
            )


def discover_root(explicit: str | None = None) -> Path:
    if explicit:
        root = Path(explicit).resolve()
    else:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            text=True,
            capture_output=True,
            check=True,
        )
        root = Path(result.stdout.strip()).resolve()
    if not (root / ".git").exists():
        result = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode != 0 or result.stdout.strip() != "true":
            raise ArchiveError(f"not a Git worktree: {root}")
    return root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", help="target repository; defaults to Git root")
    commands = parser.add_subparsers(dest="command", required=True)

    status = commands.add_parser("status")
    status.add_argument("--json", action="store_true")

    bootstrap = commands.add_parser("bootstrap")
    bootstrap.add_argument("--agent", choices=("codex", "claude"), required=True)

    commands.add_parser("validate")

    archive = commands.add_parser("archive")
    archive.add_argument("--agent", choices=("codex", "claude"), required=True)
    archive.add_argument("--expected-revision", type=int, required=True)
    archive.add_argument("--summary", required=True)
    archive.add_argument("--commit", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        project = ArchiveProject(discover_root(args.repo))
        if args.command == "status":
            payload = project.status_payload()
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"revision: {payload['archive_revision']}")
                print(f"updated: {payload['updated_at']} by {payload['updated_by']}")
                print(f"codename: {payload['active_codename']}")
                for line in payload["now"]:
                    print(f"- {line}")
            return 0
        if args.command == "bootstrap":
            payload = project.status_payload()
            print(f"agent: {args.agent}")
            print(f"archive_revision: {payload['archive_revision']}")
            print("read_order:")
            for path in project.protocol["bootstrap_files"]:
                print(f"- {path}")
            print(f"active_codename: {payload['active_codename']}")
            print("Archive only against this revision; reload if it changes.")
            return 0
        if args.command == "validate":
            errors, warnings = project.validate()
            for warning in warnings:
                print(f"WARNING: {warning}")
            for error in errors:
                print(f"ERROR: {error}", file=sys.stderr)
            if errors:
                print(
                    f"validate: FAIL ({len(errors)} errors, {len(warnings)} warnings)",
                    file=sys.stderr,
                )
                return 1
            print(f"validate: OK ({len(warnings)} warnings)")
            return 0
        if args.command == "archive":
            revision = project.archive(
                agent=args.agent,
                expected_revision=args.expected_revision,
                summary=args.summary,
                commit=args.commit,
            )
            print(
                f"archive: OK r{args.expected_revision} -> r{revision} ({args.agent})"
            )
            return 0
        raise ArchiveError(f"unsupported command: {args.command}")
    except (
        ArchiveError,
        OSError,
        subprocess.CalledProcessError,
        json.JSONDecodeError,
    ) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
