from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_archive_kit.installer import (
    INSTALL_MANIFEST,
    adopt_project,
    check_project,
    init_project,
    upgrade_project,
)
from agent_archive_kit.runtime import ArchiveError


def git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *arguments],
        cwd=root,
        text=True,
        capture_output=True,
        check=True,
    )


def make_repo(parent: Path) -> Path:
    root = parent / "repo"
    git(parent, "init", "-b", "main", str(root))
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "business.txt").write_text("existing\n", encoding="utf-8")
    git(root, "add", "business.txt")
    git(root, "commit", "-m", "initial")
    return root


class InstallerTest(unittest.TestCase):
    def test_init_profiles_are_strict_clean(self) -> None:
        for profile in ("core", "research"):
            with (
                self.subTest(profile=profile),
                tempfile.TemporaryDirectory() as temporary,
            ):
                root = make_repo(Path(temporary))
                result = init_project(
                    root,
                    profile=profile,
                    agents=("codex", "claude"),
                    project="example",
                    codename="main",
                    confirm=True,
                )
                self.assertFalse(result.dry_run)
                errors, warnings, payload = check_project(root, strict=True)
                self.assertEqual(errors, [])
                self.assertEqual(warnings, [])
                self.assertEqual(payload["profile"], profile)
                self.assertEqual(
                    (root / "business.txt").read_text(encoding="utf-8"), "existing\n"
                )

    def test_dry_run_has_no_writes_and_preserves_entry_content(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = make_repo(Path(temporary))
            (root / "AGENTS.md").write_text("# Existing rules\n", encoding="utf-8")
            dry = init_project(
                root,
                profile="core",
                agents=("codex",),
                project="example",
                codename="main",
                confirm=False,
            )
            self.assertTrue(dry.dry_run)
            self.assertFalse((root / INSTALL_MANIFEST).exists())
            init_project(
                root,
                profile="core",
                agents=("codex",),
                project="example",
                codename="main",
                confirm=True,
            )
            entry = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("# Existing rules", entry)
            self.assertIn("agent-archive-kit:codex:start", entry)

    def test_adopt_preserves_revision_and_memory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = make_repo(Path(temporary))
            init_project(
                root,
                profile="research",
                agents=("codex", "claude"),
                project="example",
                codename="main",
                confirm=True,
            )
            memory = root / "docs/agent/memory/MEMORY.md"
            before = memory.read_text(encoding="utf-8")
            (root / INSTALL_MANIFEST).unlink()
            result = adopt_project(
                root,
                profile="research",
                agents=("codex", "claude"),
                project="example",
                codename="main",
                confirm=True,
            )
            self.assertFalse(result.dry_run)
            self.assertEqual(memory.read_text(encoding="utf-8"), before)

    def test_upgrade_refuses_modified_managed_file_then_backs_up(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = make_repo(Path(temporary))
            init_project(
                root,
                profile="core",
                agents=("codex", "claude"),
                project="example",
                codename="main",
                confirm=True,
            )
            protocol = root / "docs/agent/ARCHIVE_PROTOCOL.md"
            protocol.write_text(
                protocol.read_text(encoding="utf-8") + "\nlocal edit\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ArchiveError, "upgrade refused"):
                upgrade_project(
                    root,
                    to_version=None,
                    force_managed=False,
                    confirm=True,
                )
            result = upgrade_project(
                root,
                to_version=None,
                force_managed=True,
                confirm=True,
            )
            self.assertTrue(any(item.startswith("backup:") for item in result.warnings))
            backups = list((root / "docs/agent/backups").rglob("ARCHIVE_PROTOCOL.md"))
            self.assertEqual(len(backups), 1)
            self.assertIn("local edit", backups[0].read_text(encoding="utf-8"))

    def test_manifest_is_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = make_repo(Path(temporary))
            init_project(
                root,
                profile="core",
                agents=("claude",),
                project="example",
                codename="main",
                confirm=True,
            )
            manifest = json.loads((root / INSTALL_MANIFEST).read_text(encoding="utf-8"))
            self.assertEqual(manifest["agents"], ["claude"])
            self.assertNotIn("AGENTS.md", manifest["marker_blocks"])


if __name__ == "__main__":
    unittest.main()
