from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_archive_kit.installer import init_project
from agent_archive_kit.verify import transaction_check


def git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)


class ContractTest(unittest.TestCase):
    def test_transaction_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            root = parent / "repo"
            git(parent, "init", "-b", "main", str(root))
            git(root, "config", "user.name", "Test")
            git(root, "config", "user.email", "test@example.invalid")
            (root / ".gitkeep").touch()
            git(root, "add", ".gitkeep")
            git(root, "commit", "-m", "initial")
            init_project(
                root,
                profile="research",
                agents=("codex", "claude"),
                project="example",
                codename="main",
                confirm=True,
            )
            git(root, "add", ".")
            git(root, "commit", "-m", "install")
            result = transaction_check(root)
            self.assertEqual(result["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
