"""Black-box portability and transaction verification."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from .installer import INSTALL_MANIFEST, check_project, load_manifest
from .runtime import ArchiveError, ArchiveProject, read_text


def run(
    arguments: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=check,
    )


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tracked_installation_files(root: Path) -> list[str]:
    manifest = load_manifest(root)
    paths = set(manifest["managed_files"])
    paths.update(manifest["mutable_files"])
    paths.update(manifest["marker_blocks"])
    paths.add(str(INSTALL_MANIFEST))
    return sorted(paths)


def clean_clone(root: Path, destination: Path) -> Path:
    run(
        ["git", "clone", "--local", "--no-hardlinks", str(root), str(destination)],
        cwd=root,
    )
    return destination


def static_check(root: Path) -> dict[str, str]:
    errors, warnings, _ = check_project(root, strict=True)
    if errors:
        raise ArchiveError("; ".join(errors))
    if warnings:
        raise ArchiveError("; ".join(warnings))
    paths = tracked_installation_files(root)
    missing = []
    for path in paths:
        result = run(
            ["git", "ls-files", "--error-unmatch", "--", path],
            cwd=root,
            check=False,
        )
        if result.returncode:
            missing.append(path)
    if missing:
        raise ArchiveError(
            "archive installation is not tracked by Git: " + ", ".join(missing)
        )
    with tempfile.TemporaryDirectory(prefix="agent-archive-static-") as temporary:
        clone = clean_clone(root, Path(temporary) / "repo")
        clone_errors, clone_warnings, _ = check_project(clone, strict=True)
        if clone_errors or clone_warnings:
            raise ArchiveError(
                "clean-clone check failed: "
                + "; ".join([*clone_errors, *clone_warnings])
            )
    return {"name": "static", "status": "PASS", "detail": "clean clone is strict-clean"}


def runtime_command(root: Path, *arguments: str) -> list[str]:
    return [os.fspath(Path(os.sys.executable)), "scripts/agent_memory.py", *arguments]


def transaction_check(root: Path) -> dict[str, str]:
    with tempfile.TemporaryDirectory(prefix="agent-archive-transaction-") as temporary:
        clone = clean_clone(root, Path(temporary) / "repo")
        run(["git", "config", "user.name", "Archive Contract Test"], cwd=clone)
        run(["git", "config", "user.email", "archive-test@example.invalid"], cwd=clone)
        project = ArchiveProject(clone)
        initial = int(project.status_payload()["archive_revision"])

        first = run(
            runtime_command(
                clone,
                "archive",
                "--agent",
                "codex",
                "--expected-revision",
                str(initial),
                "--summary",
                "contract-success",
            ),
            cwd=clone,
        )
        if "archive: OK" not in first.stdout:
            raise ArchiveError("positive archive did not report success")
        after_first = int(project.status_payload()["archive_revision"])
        if after_first != initial + 1:
            raise ArchiveError("positive archive did not increment exactly once")

        memory = clone / "docs/agent/memory/MEMORY.md"
        log = clone / "docs/agent/archive-log.yaml"
        before_stale = (file_hash(memory), file_hash(log))
        stale = run(
            runtime_command(
                clone,
                "archive",
                "--agent",
                "claude",
                "--expected-revision",
                str(initial),
                "--summary",
                "must-fail",
            ),
            cwd=clone,
            check=False,
        )
        if stale.returncode == 0 or before_stale != (file_hash(memory), file_hash(log)):
            raise ArchiveError("stale revision was not rejected without writes")

        expected = initial + 1
        commands = [
            runtime_command(
                clone,
                "archive",
                "--agent",
                agent,
                "--expected-revision",
                str(expected),
                "--summary",
                f"concurrent-{agent}",
            )
            for agent in ("codex", "claude")
        ]
        processes = [
            subprocess.Popen(
                command,
                cwd=clone,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for command in commands
        ]
        results = [
            process.communicate() + (process.returncode,) for process in processes
        ]
        if sum(1 for _, _, code in results if code == 0) != 1:
            raise ArchiveError(f"concurrency contract failed: {results!r}")
        if int(project.status_payload()["archive_revision"]) != expected + 1:
            raise ArchiveError("concurrent archive produced the wrong revision")

        for failpoint, code in (("after-memory", 86), ("after-log", 87)):
            revision = int(project.status_payload()["archive_revision"])
            environment = os.environ.copy()
            environment["AGENT_ARCHIVE_FAILPOINT"] = failpoint
            crashed = run(
                runtime_command(
                    clone,
                    "archive",
                    "--agent",
                    "codex",
                    "--expected-revision",
                    str(revision),
                    "--summary",
                    f"recover-{failpoint}",
                ),
                cwd=clone,
                env=environment,
                check=False,
            )
            if crashed.returncode != code:
                raise ArchiveError(
                    f"failpoint {failpoint} returned {crashed.returncode}, expected {code}"
                )
            recovered = ArchiveProject(clone).status_payload()
            if int(recovered["archive_revision"]) != revision + 1:
                raise ArchiveError(f"failed to recover {failpoint}")

        unrelated = clone / "business.txt"
        unrelated.write_text("preserve staged content\n", encoding="utf-8")
        run(["git", "add", "business.txt"], cwd=clone)
        revision = int(project.status_payload()["archive_revision"])
        run(
            runtime_command(
                clone,
                "archive",
                "--agent",
                "claude",
                "--expected-revision",
                str(revision),
                "--summary",
                "commit-isolation",
                "--commit",
            ),
            cwd=clone,
        )
        staged = run(
            ["git", "diff", "--cached", "--name-only"], cwd=clone
        ).stdout.splitlines()
        committed = run(
            ["git", "show", "--pretty=format:", "--name-only", "HEAD"], cwd=clone
        ).stdout.splitlines()
        if "business.txt" not in staged or "business.txt" in committed:
            raise ArchiveError(
                "checkpoint commit did not preserve unrelated staged work"
            )
        errors, warnings, _ = check_project(clone, strict=True)
        if errors or warnings:
            raise ArchiveError("; ".join([*errors, *warnings]))
    return {
        "name": "transaction",
        "status": "PASS",
        "detail": "revision, lock, recovery, and commit isolation passed",
    }


def handoff_check(root: Path) -> dict[str, str]:
    if os.environ.get("AGENT_ARCHIVE_E2E") != "1":
        return {
            "name": "handoff",
            "status": "SKIP",
            "detail": "set AGENT_ARCHIVE_E2E=1 for the credentialed release gate",
        }
    codex = shutil.which("codex")
    claude = shutil.which("claude")
    if not codex or not claude:
        raise ArchiveError("handoff requires both codex and claude CLIs")
    with tempfile.TemporaryDirectory(prefix="agent-archive-handoff-") as temporary:
        clone = clean_clone(root, Path(temporary) / "repo")
        canaries = [f"CANARY-{uuid.uuid4().hex}" for _ in range(5)]
        bootstrap = ArchiveProject(clone).protocol["bootstrap_files"]
        if len(bootstrap) != 5:
            raise ArchiveError("handoff Gate requires the research profile")
        for relative, canary in zip(bootstrap, canaries):
            path = clone / relative
            path.write_text(
                read_text(path).rstrip() + f"\n\n<!-- {canary} -->\n",
                encoding="utf-8",
            )
        prompt = (
            "Follow the repository startup instructions. Return only the five "
            "CANARY-* values you read, in startup order, plus archive_revision."
        )
        codex_read = run(
            [
                codex,
                "--ask-for-approval",
                "never",
                "-c",
                'model_reasoning_effort="low"',
                "exec",
                "-C",
                str(clone),
                "--sandbox",
                "read-only",
                "--ephemeral",
                prompt,
            ],
            cwd=clone,
        ).stdout
        if any(canary not in codex_read for canary in canaries):
            raise ArchiveError("Codex cold start missed a canary")
        claude_read = run(
            [
                claude,
                "-p",
                "--no-session-persistence",
                "--permission-mode",
                "dontAsk",
                "--effort",
                "low",
                prompt,
                "--tools",
                "Read,Bash",
            ],
            cwd=clone,
        ).stdout
        if any(canary not in claude_read for canary in canaries):
            raise ArchiveError("Claude cold start missed a canary")

        starting_revision = int(
            ArchiveProject(clone).status_payload()["archive_revision"]
        )
        codex_sentinel = f"HANDOFF-CODEX-{uuid.uuid4().hex}"
        codex_archive = run(
            [
                codex,
                "--ask-for-approval",
                "never",
                "-c",
                'model_reasoning_effort="low"',
                "exec",
                "-C",
                str(clone),
                "--sandbox",
                "workspace-write",
                "--ephemeral",
                (
                    "Use the repository project-archive skill to persist this verified "
                    f"handoff sentinel: {codex_sentinel}. Do not commit. Finish the "
                    "archive transaction and report the new revision."
                ),
            ],
            cwd=clone,
        )
        after_codex = ArchiveProject(clone).status_payload()
        if int(after_codex["archive_revision"]) != starting_revision + 1:
            raise ArchiveError(
                "Codex handoff archive did not increment exactly one revision: "
                + codex_archive.stdout[-1000:]
            )
        archive_text = "\n".join(
            read_text(path)
            for path in (clone / "docs/agent").rglob("*.md")
            if path.is_file()
        )
        if codex_sentinel not in archive_text:
            raise ArchiveError("Codex archive did not persist its sentinel")

        claude_sentinel = f"HANDOFF-CLAUDE-{uuid.uuid4().hex}"
        claude_archive = run(
            [
                claude,
                "-p",
                "--no-session-persistence",
                "--permission-mode",
                "acceptEdits",
                "--effort",
                "low",
                (
                    "Follow the repository startup instructions. Confirm you can read "
                    f"{codex_sentinel}, then use the project-archive skill to persist "
                    f"this verified handoff sentinel: {claude_sentinel}. Do not commit. "
                    "Finish the archive transaction and report the new revision."
                ),
                "--tools",
                "Read,Edit,Bash",
            ],
            cwd=clone,
        )
        after_claude = ArchiveProject(clone).status_payload()
        if int(after_claude["archive_revision"]) != starting_revision + 2:
            raise ArchiveError(
                "Claude handoff archive did not increment exactly one revision: "
                + claude_archive.stdout[-1000:]
            )
        archive_text = "\n".join(
            read_text(path)
            for path in (clone / "docs/agent").rglob("*.md")
            if path.is_file()
        )
        if claude_sentinel not in archive_text:
            raise ArchiveError("Claude archive did not persist its sentinel")

        final_read = run(
            [
                codex,
                "--ask-for-approval",
                "never",
                "-c",
                'model_reasoning_effort="low"',
                "exec",
                "-C",
                str(clone),
                "--sandbox",
                "read-only",
                "--ephemeral",
                (
                    "Follow the repository startup instructions. Return only both "
                    "HANDOFF-* sentinel values and archive_revision."
                ),
            ],
            cwd=clone,
        ).stdout
        if codex_sentinel not in final_read or claude_sentinel not in final_read:
            raise ArchiveError("final Codex cold start missed a handoff sentinel")
    return {
        "name": "handoff",
        "status": "PASS",
        "detail": "fresh Codex and Claude completed a two-way archive handoff",
    }


def verify_project(root: Path, *, mode: str) -> dict[str, object]:
    root = root.resolve()
    selected = {
        "static": ("static",),
        "transaction": ("transaction",),
        "handoff": ("handoff",),
        "all": ("static", "transaction", "handoff"),
    }[mode]
    checks = []
    failed = False
    for name in selected:
        try:
            result = {
                "static": static_check,
                "transaction": transaction_check,
                "handoff": handoff_check,
            }[name](root)
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
            result = {"name": name, "status": "FAIL", "detail": detail}
            failed = True
        except (ArchiveError, OSError) as exc:
            result = {"name": name, "status": "FAIL", "detail": str(exc)}
            failed = True
        checks.append(result)
    if failed:
        status = "FAIL"
    elif all(item["status"] == "SKIP" for item in checks):
        status = "SKIP"
    else:
        status = "PASS"
    return {"status": status, "checks": checks}
