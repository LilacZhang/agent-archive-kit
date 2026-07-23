"""Command-line interface for installing and verifying agent archive projects."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .installer import (
    adopt_project,
    check_project,
    init_project,
    upgrade_project,
)
from .runtime import ArchiveError
from .verify import verify_project


def parse_agents(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


def print_operation(result: object, as_json: bool) -> None:
    payload = result.payload()
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    mode = "dry-run" if payload["dry_run"] else "complete"
    print(f"{payload['action']}: {mode}")
    for path in payload["changed"]:
        print(f"- {path}")
    for warning in payload["warnings"]:
        print(f"WARNING: {warning}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--repo",
        default=".",
        help="target Git repository root (default: current directory)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    for name in ("init", "adopt"):
        command = commands.add_parser(name)
        command.add_argument("--profile", choices=("core", "research"), required=True)
        command.add_argument(
            "--agents",
            type=parse_agents,
            default=("codex", "claude"),
            help="comma-separated codex,claude (default: both)",
        )
        command.add_argument("--project", required=True)
        command.add_argument("--codename", required=True)
        command.add_argument("--confirm", action="store_true")
        command.add_argument("--json", action="store_true")

    check = commands.add_parser("check")
    check.add_argument("--strict", action="store_true")
    check.add_argument("--json", action="store_true")

    upgrade = commands.add_parser("upgrade")
    upgrade.add_argument("--to")
    upgrade.add_argument("--force-managed", action="store_true")
    upgrade.add_argument("--confirm", action="store_true")
    upgrade.add_argument("--json", action="store_true")

    verify = commands.add_parser("verify")
    verify.add_argument(
        "--mode",
        choices=("static", "transaction", "handoff", "all"),
        default="all",
    )
    verify.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repo).resolve()
    try:
        if args.command == "init":
            result = init_project(
                root,
                profile=args.profile,
                agents=args.agents,
                project=args.project,
                codename=args.codename,
                confirm=args.confirm,
            )
            print_operation(result, args.json)
            return 0
        if args.command == "adopt":
            result = adopt_project(
                root,
                profile=args.profile,
                agents=args.agents,
                project=args.project,
                codename=args.codename,
                confirm=args.confirm,
            )
            print_operation(result, args.json)
            return 0
        if args.command == "check":
            errors, warnings, payload = check_project(root, strict=args.strict)
            result = {**payload, "errors": errors, "warnings": warnings}
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                for warning in warnings:
                    print(f"WARNING: {warning}")
                for error in errors:
                    print(f"ERROR: {error}", file=sys.stderr)
                print(
                    f"check: {'FAIL' if errors else 'OK'} "
                    f"({len(errors)} errors, {len(warnings)} warnings)"
                )
            return 1 if errors else 0
        if args.command == "upgrade":
            result = upgrade_project(
                root,
                to_version=args.to,
                force_managed=args.force_managed,
                confirm=args.confirm,
            )
            print_operation(result, args.json)
            return 0
        if args.command == "verify":
            payload = verify_project(root, mode=args.mode)
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                for item in payload["checks"]:
                    print(f"{item['name']}: {item['status']}")
                    if item.get("detail"):
                        print(f"  {item['detail']}")
                print(f"verify: {payload['status']}")
            return 0 if payload["status"] in {"PASS", "SKIP"} else 1
        raise ArchiveError(f"unsupported command: {args.command}")
    except (ArchiveError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
