"""Safe installation, adoption, and upgrade operations."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .runtime import ArchiveError, ArchiveProject, atomic_write, read_text
from .templates import (
    AGENTS_END,
    AGENTS_START,
    CLAUDE_END,
    CLAUDE_START,
    InstallationSpec,
    claude_entry,
    codex_entry,
    initial_commit,
    managed_text_files,
    mutable_files,
    now_iso,
)


INSTALL_MANIFEST = Path("docs/agent/install-manifest.json")


@dataclass
class OperationResult:
    action: str
    changed: list[str]
    warnings: list[str]
    dry_run: bool

    def payload(self) -> dict[str, object]:
        return {
            "action": self.action,
            "dry_run": self.dry_run,
            "changed": self.changed,
            "warnings": self.warnings,
        }


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ensure_git_root(root: Path) -> Path:
    root = root.resolve()
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise ArchiveError(f"not a Git repository: {root}")
    discovered = Path(result.stdout.strip()).resolve()
    if discovered != root:
        raise ArchiveError(f"target must be the Git root: {discovered}")
    if subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    ).returncode:
        raise ArchiveError("target repository must have an initial commit")
    return root


def validate_options(profile: str, agents: tuple[str, ...]) -> tuple[str, ...]:
    if profile not in {"core", "research"}:
        raise ArchiveError(f"unsupported profile: {profile}")
    normalized = tuple(sorted(set(agents)))
    if not normalized or any(agent not in {"codex", "claude"} for agent in normalized):
        raise ArchiveError("agents must contain codex and/or claude")
    return normalized


def source_text(name: str) -> str:
    return read_text(Path(__file__).with_name(name))


def make_spec(
    root: Path,
    *,
    profile: str,
    agents: tuple[str, ...],
    project: str,
    codename: str,
) -> InstallationSpec:
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", codename):
        raise ArchiveError(
            "codename must start with a lowercase letter/digit and contain "
            "only lowercase letters, digits, dot, underscore, or hyphen"
        )
    if not project.strip():
        raise ArchiveError("project name cannot be empty")
    return InstallationSpec(
        root=ensure_git_root(root),
        profile=profile,
        agents=validate_options(profile, agents),
        project=project.strip(),
        codename=codename,
        version=__version__,
    )


def render_files(
    spec: InstallationSpec, *, include_mutable: bool
) -> tuple[dict[str, str], dict[str, str]]:
    managed = managed_text_files(
        spec,
        runtime_source=source_text("runtime.py"),
        launcher_source=source_text("target_launcher.py"),
    )
    mutable = {}
    if include_mutable:
        mutable = mutable_files(spec, initial_commit(spec.root), now_iso())
    return managed, mutable


def extract_marker(text: str, start: str, end: str) -> str | None:
    start_count = text.count(start)
    end_count = text.count(end)
    if start_count == end_count == 0:
        return None
    if start_count != 1 or end_count != 1:
        raise ArchiveError(f"malformed managed marker block: {start}")
    start_index = text.index(start)
    end_index = text.index(end) + len(end)
    if end_index <= start_index:
        raise ArchiveError(f"malformed managed marker order: {start}")
    return text[start_index:end_index]


def merge_marker(text: str, block: str, start: str, end: str) -> str:
    existing = extract_marker(text, start, end)
    if existing is None:
        prefix = text.rstrip()
        return (prefix + "\n\n" if prefix else "") + block.rstrip() + "\n"
    return text.replace(existing, block.rstrip()).rstrip() + "\n"


def entry_updates(spec: InstallationSpec) -> dict[str, str]:
    updates = {}
    if "codex" in spec.agents:
        path = spec.root / "AGENTS.md"
        updates["AGENTS.md"] = merge_marker(
            read_text(path) if path.is_file() else "",
            codex_entry(spec),
            AGENTS_START,
            AGENTS_END,
        )
    if "claude" in spec.agents:
        path = spec.root / "CLAUDE.md"
        updates["CLAUDE.md"] = merge_marker(
            read_text(path) if path.is_file() else "",
            claude_entry(spec),
            CLAUDE_START,
            CLAUDE_END,
        )
    return updates


def build_manifest(
    spec: InstallationSpec,
    managed: dict[str, str],
    mutable: dict[str, str],
) -> str:
    markers = {}
    if "codex" in spec.agents:
        markers["AGENTS.md"] = sha256_text(codex_entry(spec))
    if "claude" in spec.agents:
        markers["CLAUDE.md"] = sha256_text(claude_entry(spec))
    payload = {
        "manifest_version": 1,
        "kit_version": spec.version,
        "profile": spec.profile,
        "agents": list(spec.agents),
        "project": spec.project,
        "codename": spec.codename,
        "managed_files": {
            path: sha256_text(text) for path, text in sorted(managed.items())
        },
        "mutable_files": sorted(mutable),
        "marker_blocks": markers,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def restore_files(root: Path, snapshots: dict[str, str | None]) -> None:
    for relative, old_text in snapshots.items():
        path = root / relative
        if old_text is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write(path, old_text)


def apply_transaction(root: Path, files: dict[str, str]) -> None:
    snapshots = {
        relative: read_text(root / relative) if (root / relative).is_file() else None
        for relative in files
    }
    try:
        for relative, text in files.items():
            atomic_write(root / relative, text)
    except BaseException:
        restore_files(root, snapshots)
        raise


def init_project(
    root: Path,
    *,
    profile: str,
    agents: tuple[str, ...],
    project: str,
    codename: str,
    confirm: bool,
) -> OperationResult:
    spec = make_spec(
        root,
        profile=profile,
        agents=agents,
        project=project,
        codename=codename,
    )
    manifest_path = spec.root / INSTALL_MANIFEST
    if manifest_path.exists():
        raise ArchiveError("project is already installed; use upgrade")
    managed, mutable = render_files(spec, include_mutable=True)
    conflicts = []
    for relative, desired in managed.items():
        path = spec.root / relative
        if path.exists() and (not path.is_file() or read_text(path) != desired):
            conflicts.append(relative)
    for relative in mutable:
        if (spec.root / relative).exists():
            conflicts.append(relative)
    if conflicts:
        raise ArchiveError(
            "init never overwrites existing archive files; use adopt after "
            "reconciling: " + ", ".join(sorted(conflicts))
        )
    entries = entry_updates(spec)
    manifest = build_manifest(spec, managed, mutable)
    files = {**managed, **mutable, **entries, str(INSTALL_MANIFEST): manifest}
    changed = [
        relative
        for relative, desired in files.items()
        if not (spec.root / relative).is_file()
        or read_text(spec.root / relative) != desired
    ]
    if not confirm:
        return OperationResult("init", sorted(changed), [], True)
    snapshots = {
        relative: read_text(spec.root / relative)
        if (spec.root / relative).is_file()
        else None
        for relative in files
    }
    try:
        apply_transaction(spec.root, files)
        errors, warnings = ArchiveProject(spec.root).validate()
        if errors:
            raise ArchiveError("post-install validation failed: " + "; ".join(errors))
    except BaseException:
        restore_files(spec.root, snapshots)
        raise
    return OperationResult("init", sorted(changed), warnings, False)


def load_manifest(root: Path) -> dict[str, object]:
    path = root / INSTALL_MANIFEST
    if not path.is_file():
        raise ArchiveError("installation manifest is missing; use init or adopt")
    return json.loads(read_text(path))


def spec_from_manifest(root: Path, manifest: dict[str, object]) -> InstallationSpec:
    return InstallationSpec(
        root=ensure_git_root(root),
        profile=str(manifest["profile"]),
        agents=tuple(str(item) for item in manifest["agents"]),
        project=str(manifest["project"]),
        codename=str(manifest["codename"]),
        version=__version__,
    )


def marker_integrity(
    root: Path, spec: InstallationSpec, manifest: dict[str, object]
) -> list[str]:
    errors = []
    expected = manifest.get("marker_blocks", {})
    blocks = {
        "AGENTS.md": (AGENTS_START, AGENTS_END, codex_entry(spec)),
        "CLAUDE.md": (CLAUDE_START, CLAUDE_END, claude_entry(spec)),
    }
    for relative, expected_hash in expected.items():
        path = root / relative
        if not path.is_file():
            errors.append(f"missing entry file: {relative}")
            continue
        start, end, _ = blocks[relative]
        block = extract_marker(read_text(path), start, end)
        if block is None or sha256_text(block) != expected_hash:
            errors.append(f"modified managed marker: {relative}")
    return errors


def modified_marker_paths(
    root: Path, spec: InstallationSpec, manifest: dict[str, object]
) -> list[str]:
    modified = []
    expected = manifest.get("marker_blocks", {})
    blocks = {
        "AGENTS.md": (AGENTS_START, AGENTS_END),
        "CLAUDE.md": (CLAUDE_START, CLAUDE_END),
    }
    for relative, expected_hash in expected.items():
        path = root / relative
        if not path.is_file():
            modified.append(relative)
            continue
        start, end = blocks[relative]
        block = extract_marker(read_text(path), start, end)
        if block is None or sha256_text(block) != expected_hash:
            modified.append(relative)
    return modified


def check_project(
    root: Path, *, strict: bool
) -> tuple[list[str], list[str], dict[str, object]]:
    root = ensure_git_root(root)
    manifest = load_manifest(root)
    spec = spec_from_manifest(root, manifest)
    errors = []
    for relative, expected_hash in manifest["managed_files"].items():
        path = root / relative
        if not path.is_file():
            errors.append(f"missing managed file: {relative}")
        elif sha256_text(read_text(path)) != expected_hash:
            errors.append(f"modified managed file: {relative}")
    errors.extend(marker_integrity(root, spec, manifest))
    runtime_errors, warnings = ArchiveProject(root).validate()
    errors.extend(runtime_errors)
    if strict and warnings:
        errors.extend(f"strict warning: {warning}" for warning in warnings)
    payload = {
        "kit_version": manifest["kit_version"],
        "profile": manifest["profile"],
        "agents": manifest["agents"],
        "archive": ArchiveProject(root).status_payload(),
    }
    return sorted(set(errors)), sorted(set(warnings)), payload


def adopt_project(
    root: Path,
    *,
    profile: str,
    agents: tuple[str, ...],
    project: str,
    codename: str,
    confirm: bool,
) -> OperationResult:
    spec = make_spec(
        root,
        profile=profile,
        agents=agents,
        project=project,
        codename=codename,
    )
    if (spec.root / INSTALL_MANIFEST).exists():
        raise ArchiveError("project already has an install manifest")
    managed, mutable_template = render_files(spec, include_mutable=True)
    mismatches = []
    for relative, desired in managed.items():
        path = spec.root / relative
        if not path.is_file() or read_text(path) != desired:
            mismatches.append(relative)
    missing_mutable = [
        relative
        for relative in mutable_template
        if not (spec.root / relative).is_file()
    ]
    if mismatches or missing_mutable:
        details = []
        if mismatches:
            details.append("managed mismatch: " + ", ".join(sorted(mismatches)))
        if missing_mutable:
            details.append(
                "missing project data: " + ", ".join(sorted(missing_mutable))
            )
        raise ArchiveError("adopt refused; " + "; ".join(details))
    entries = entry_updates(spec)
    mutable = {
        relative: read_text(spec.root / relative) for relative in mutable_template
    }
    manifest = build_manifest(spec, managed, mutable)
    files = {**entries, str(INSTALL_MANIFEST): manifest}
    changed = [
        relative
        for relative, text in files.items()
        if not (spec.root / relative).is_file()
        or read_text(spec.root / relative) != text
    ]
    if not confirm:
        return OperationResult("adopt", sorted(changed), [], True)
    snapshots = {
        relative: read_text(spec.root / relative)
        if (spec.root / relative).is_file()
        else None
        for relative in files
    }
    try:
        apply_transaction(spec.root, files)
        errors, warnings = check_project(spec.root, strict=False)[:2]
        if errors:
            raise ArchiveError("post-adopt validation failed: " + "; ".join(errors))
    except BaseException:
        restore_files(spec.root, snapshots)
        raise
    return OperationResult("adopt", sorted(changed), warnings, False)


def backup_modified(root: Path, paths: list[str]) -> Path:
    dt_stamp = now_iso().replace(":", "").replace("+", "_")
    backup_root = root / "docs" / "agent" / "backups" / dt_stamp
    for relative in paths:
        path = root / relative
        if path.is_file():
            atomic_write(backup_root / relative, read_text(path))
    return backup_root


def upgrade_project(
    root: Path,
    *,
    to_version: str | None,
    force_managed: bool,
    confirm: bool,
) -> OperationResult:
    root = ensure_git_root(root)
    if to_version and to_version != __version__:
        raise ArchiveError(
            f"this executable is v{__version__}; invoke the requested Git tag "
            f"v{to_version} before upgrading"
        )
    old_manifest = load_manifest(root)
    spec = spec_from_manifest(root, old_manifest)
    managed, _ = render_files(spec, include_mutable=False)
    modified = []
    for relative, old_hash in old_manifest["managed_files"].items():
        path = root / relative
        if not path.is_file() or sha256_text(read_text(path)) != old_hash:
            modified.append(relative)
    modified.extend(modified_marker_paths(root, spec, old_manifest))
    modified = sorted(set(modified))
    if modified and not force_managed:
        raise ArchiveError(
            "upgrade refused because managed content changed: " + ", ".join(modified)
        )
    entries = entry_updates(spec)
    mutable_names = {
        str(item): read_text(root / str(item))
        for item in old_manifest["mutable_files"]
        if (root / str(item)).is_file()
    }
    manifest = build_manifest(spec, managed, mutable_names)
    files = {**managed, **entries, str(INSTALL_MANIFEST): manifest}
    changed = [
        relative
        for relative, text in files.items()
        if not (root / relative).is_file() or read_text(root / relative) != text
    ]
    warnings = []
    if modified:
        warnings.append("managed changes will be backed up: " + ", ".join(modified))
    if not confirm:
        return OperationResult("upgrade", sorted(changed), warnings, True)
    snapshots = {
        relative: read_text(root / relative) if (root / relative).is_file() else None
        for relative in files
    }
    if modified:
        backup = backup_modified(root, modified)
        warnings.append(f"backup: {backup.relative_to(root)}")
    try:
        apply_transaction(root, files)
        errors, check_warnings, _ = check_project(root, strict=False)
        warnings.extend(check_warnings)
        if errors:
            raise ArchiveError("post-upgrade validation failed: " + "; ".join(errors))
    except BaseException:
        restore_files(root, snapshots)
        raise
    return OperationResult("upgrade", sorted(changed), sorted(set(warnings)), False)
