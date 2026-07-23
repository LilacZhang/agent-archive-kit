"""Deterministic target-repository templates."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


AGENTS_START = "<!-- agent-archive-kit:codex:start -->"
AGENTS_END = "<!-- agent-archive-kit:codex:end -->"
CLAUDE_START = "<!-- agent-archive-kit:claude:start -->"
CLAUDE_END = "<!-- agent-archive-kit:claude:end -->"


@dataclass(frozen=True)
class InstallationSpec:
    root: Path
    profile: str
    agents: tuple[str, ...]
    project: str
    codename: str
    version: str


def initial_commit(root: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def now_iso() -> str:
    return dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def workflow_names(profile: str) -> tuple[str, ...]:
    if profile == "core":
        return ("project-archive",)
    if profile == "research":
        return ("project-archive", "experiment-review", "cross-review")
    raise ValueError(f"unsupported profile: {profile}")


def bootstrap_files(profile: str) -> list[str]:
    files = [
        "docs/agent/PROJECT_RULES.md",
        "docs/agent/memory/MEMORY.md",
    ]
    if profile == "research":
        files.extend(
            [
                "docs/agent/memory/experiment-plan.md",
                "docs/agent/memory/theory-ledger.md",
            ]
        )
    files.append("docs/agent/memory/active-context.md")
    return files


def codex_entry(spec: InstallationSpec) -> str:
    order = "\n".join(
        f"{index}. `{path}`"
        for index, path in enumerate(bootstrap_files(spec.profile), start=1)
    )
    skills = "\n".join(
        f"- `docs/agent/skills/codex/{name}/SKILL.md`"
        for name in workflow_names(spec.profile)
    )
    return f"""{AGENTS_START}
# Shared Agent Archive

Repository memory is the source of truth. Before any task, read in order:

{order}

Use the matching repository skill for archive/review workflows. If native
`.agents/skills/` is unavailable, use these portable sources:

{skills}

Never use session resume or user-directory memory as project truth. Follow
`docs/agent/ARCHIVE_PROTOCOL.md`.
{AGENTS_END}"""


def claude_entry(spec: InstallationSpec) -> str:
    order = "\n".join(f"@{path}" for path in bootstrap_files(spec.profile))
    return f"""{CLAUDE_START}
# Shared Agent Archive

Repository memory is the source of truth. Before any task, read in order:

{order}

Use the matching `.claude/skills/` workflow for archive/review tasks. Never
use session resume or user-directory auto-memory as project truth. Follow
`docs/agent/ARCHIVE_PROTOCOL.md`.
{CLAUDE_END}"""


def protocol(spec: InstallationSpec) -> dict[str, object]:
    required = [
        "docs/agent/PROJECT_RULES.md",
        "docs/agent/ARCHIVE_PROTOCOL.md",
        "docs/agent/SKILL_PROTOCOL.md",
        "docs/agent/protocol.json",
        "docs/agent/install-manifest.json",
        "docs/agent/archive-log.yaml",
        "docs/agent/memory/MEMORY.md",
        "docs/agent/memory/active-context.md",
        "docs/agent/memory/decisions.md",
        "scripts/agent_memory.py",
        "scripts/agent_archive_runtime.py",
    ]
    if spec.profile == "research":
        required.extend(
            [
                "docs/agent/memory/experiment-plan.md",
                "docs/agent/memory/theory-ledger.md",
                "docs/agent/memory/completed-experiments.md",
                "docs/agent/memory/tuning-log.md",
            ]
        )
    if "codex" in spec.agents:
        required.append("AGENTS.md")
    if "claude" in spec.agents:
        required.append("CLAUDE.md")

    workflows = []
    for name in workflow_names(spec.profile):
        versioned = [f"docs/agent/workflows/{name}.md"]
        if "codex" in spec.agents:
            versioned.extend(
                [
                    f"docs/agent/skills/codex/{name}/SKILL.md",
                    f".agents/skills/{name}/SKILL.md",
                ]
            )
        if "claude" in spec.agents:
            versioned.append(f".claude/skills/{name}/SKILL.md")
        required.extend(versioned)
        workflows.append({"name": name, "version": 1, "versioned_files": versioned})
    return {
        "protocol_version": 1,
        "kit_version": spec.version,
        "profile": spec.profile,
        "agents": list(spec.agents),
        "required_files": sorted(set(required)),
        "bootstrap_files": bootstrap_files(spec.profile),
        "limits": {
            "memory_lines": 120,
            "active_context_lines": 100,
            "now_bullets": 5,
        },
        "theory_enabled": spec.profile == "research",
        "workflows": workflows,
        "commit_paths": [
            "docs/agent",
            "docs/reviews",
            "AGENTS.md",
            "CLAUDE.md",
        ],
    }


def archive_protocol(spec: InstallationSpec) -> str:
    extra = ""
    if spec.profile == "research":
        extra = """
- **Research L1**: `experiment-plan.md` indexes `docs/plans/`; Theory ledger
  tracks H/T/C; completed experiments and tuning log stay concise.

Research lifecycle:

- Keep the active plan at `docs/plans/<codename>.md`; the memory plan is an
  index plus measured Gate state.
- On a Phase/Gate transition, update the plan, detailed experiment document,
  memory index, and tuning log together.
- On termination, move the plan to
  `docs/archive/plans/YYYY-MM-DD-<codename>.md`, record the outcome, and switch
  the index.
- Save confirmed experiment/cross reviews under
  `docs/reviews/YYYY-MM-DD-<mode>-<slug>.md`; do not point memory at a
  replaceable temporary review output.
- Theory ledger IDs are H-NNN, T-NNN, and C-NNN. Allowed states are `OPEN`,
  `SUPPORTED`, `REFUTED`, `CONDITIONAL`, and `SUPERSEDED`; changes require
  verified experimental, mathematical, source-code, or literature evidence.
"""
    order = "\n".join(
        f"{index}. `{path}`"
        for index, path in enumerate(bootstrap_files(spec.profile), start=1)
    )
    return f"""# Shared Archive Protocol

Repository files under `docs/agent/` are the only project-memory source of
truth. User-directory memory, session resume, and temporary review output are
not facts.

## Startup order

{order}

Record the current `archive_revision` before doing work.

## Memory layers

- **L0 `MEMORY.md`**: at most 120 lines; NOW is the first level-2 section and
  contains 1-5 bullets.
- **L1 `memory/*.md`**: active context is at most 100 lines; Decisions use
  monotonic D-NNN IDs.
- **L2 `archive/YYYY-MM-wWW.md`**: append-only history rolled out of active
  context.
{extra}
Detailed analysis belongs in normal project documentation. Memory keeps short
conclusions and repository-relative pointers.

## Archive transaction

1. Read revision, Git status, L0/L1, active plan, and relevant evidence.
2. Verify completion with both a log marker and a plausibly sized artifact.
   Otherwise record `running`, `partial`, `blocked`, or `unknown`.
3. Append Previous active context to weekly L2; Current becomes Previous; the
   present session becomes Current.
4. Update NOW and the relevant plan/run indexes.
5. Add a Decision only for a durable project constraint.
6. Research claims must include evidence, falsifier, boundary, and a detailed
   document pointer.
7. Run `python scripts/agent_memory.py validate`.
8. Archive against the startup revision. On conflict, reload and merge.
9. Report the new revision, changed files, verified/unknown items, and next step.

The runtime owns validation, locking, revision increments, recovery journal,
and transaction log. The Agent owns semantic edits.

## Commit semantics

- “Archive” updates and validates without committing.
- “Archive and commit” creates only a whitelisted checkpoint commit named
  `chore(agent): archive rNNN <codename>`.
- Never include unrelated working-tree or staged changes.
"""


def skill_protocol() -> str:
    return """# Shared Skill Protocol

Workflow logic lives in `docs/agent/workflows/`. Codex and Claude skills are
thin trigger adapters that point to the same workflow and runtime.

All paired adapters must share a name and `workflow_version`, use repository
relative paths, and avoid copying workflow logic into SKILL.md. Validate
installed skills with:

```bash
agent-archive check --strict
```
"""


def project_rules(spec: InstallationSpec) -> str:
    profile_note = (
        "Research plan, Gate, experiment, and theory state use the research L1 files."
        if spec.profile == "research"
        else "This project uses the core project-memory profile."
    )
    return f"""# Project Rules — {spec.project}

## Project facts

- Active codename: `{spec.codename}`
- {profile_note}
- Replace this section with project-specific architecture, safety, test, and
  output-location rules. Keep archive rules in `ARCHIVE_PROTOCOL.md`.

## Completion evidence

Do not report work complete from conversation state alone. Verify the relevant
log/status signal and the resulting artifact or persisted state.

## Repository memory

`docs/agent/` is the shared Codex/Claude source of truth. Detailed work stays
in normal project documentation; memory stores short conclusions and relative
links.
"""


def memory(spec: InstallationSpec, base_commit: str, stamp: str) -> str:
    pointers = [
        "- [active-context](active-context.md) — current and previous sessions",
        "- [decisions](decisions.md) — durable project decisions",
    ]
    if spec.profile == "research":
        pointers.extend(
            [
                "- [experiment-plan](experiment-plan.md) — active plan and Gate index",
                "- [theory-ledger](theory-ledger.md) — H/T/C claims and boundaries",
                "- [completed-experiments](completed-experiments.md) — reviewed outcomes",
                "- [tuning-log](tuning-log.md) — one line per run",
            ]
        )
    return f"""---
archive_revision: 0
updated_at: {stamp}
updated_by: bootstrap
base_commit: {base_commit}
active_codename: {spec.codename}
---

# MEMORY — {spec.project}

## NOW
- Archive protocol initialized; replace this item with verified current state.

## Pointers
{chr(10).join(pointers)}
"""


def mutable_files(
    spec: InstallationSpec, base_commit: str, stamp: str
) -> dict[str, str]:
    files = {
        "docs/agent/PROJECT_RULES.md": project_rules(spec),
        "docs/agent/archive-log.yaml": (
            "protocol_version: 1\ncurrent_revision: 0\nentries:\n"
        ),
        "docs/agent/memory/MEMORY.md": memory(spec, base_commit, stamp),
        "docs/agent/memory/active-context.md": (
            "# Active Context\n\n"
            "## Current\n"
            "- Archive protocol initialized; no session archived yet.\n\n"
            "## Previous\n"
            "- None.\n"
        ),
        "docs/agent/memory/decisions.md": (
            "# Decisions\n\n"
            "> Add durable decisions newest-first using `- **D-NNN** ...`.\n"
        ),
    }
    if spec.profile == "research":
        files.update(
            {
                "docs/agent/memory/experiment-plan.md": (
                    "# Experiment Plan Index\n\n"
                    f"- Active plan: `docs/plans/{spec.codename}.md`\n"
                    "- Gate: not started.\n"
                ),
                "docs/agent/memory/theory-ledger.md": (
                    "# Theory / Hypothesis / Claim Ledger\n\n"
                    "| ID | Claim | Status | Evidence / falsifier | Links | Updated |\n"
                    "|---|---|---|---|---|---|\n"
                ),
                "docs/agent/memory/completed-experiments.md": (
                    "# Completed Experiments\n\n- None.\n"
                ),
                "docs/agent/memory/tuning-log.md": (
                    "# Tuning Log\n\n"
                    "| Run | Status | Result | Evidence |\n"
                    "|---|---|---|---|\n"
                ),
                f"docs/plans/{spec.codename}.md": (
                    f"# Plan — {spec.codename}\n\n"
                    "## Goal\n\nDefine the project goal and preregistered Gate.\n\n"
                    "## Status\n\nNot started.\n"
                ),
            }
        )
    return files


WORKFLOWS = {
    "project-archive": """# Project Archive Workflow

workflow_version: 1

1. Run `python scripts/agent_memory.py status --json` and record the revision.
2. Read L0/L1, the active plan, Decisions, and relevant evidence.
3. Verify completion using both a log/status signal and an artifact/state signal.
4. Roll active context, update NOW and relevant indexes, and add only durable
   Decisions or evidence-backed claim changes.
5. Run `python scripts/agent_memory.py validate`.
6. Run `python scripts/agent_memory.py archive --agent <codex|claude>
   --expected-revision <N> --summary <text>`.
7. Add `--commit` only when the user explicitly requests archive and commit.
8. Report revision, files, verified/unknown items, and the next action.

On revision conflict, reload and merge. Never overwrite newer repository state.
""",
    "experiment-review": """# Experiment Review Workflow

workflow_version: 1

1. Read the preregistered plan and Gate before reading conclusions.
2. Verify configuration, logs, and artifacts with independent signals.
3. Compare results to the exact Gate; label missing evidence unknown.
4. Record confounders, failed assumptions, and the smallest justified conclusion.
5. Save a user-confirmed review under `docs/reviews/`.
6. Do not update shared memory unless the user also requests archive.
""",
    "cross-review": """# Cross Review Workflow

workflow_version: 1

1. Give Codex and Claude the same question, source artifacts, and review rubric.
2. Keep their first passes independent.
3. Exchange concrete objections and evidence, then resolve agreements and
   remaining disagreements.
4. Save a user-confirmed result under `docs/reviews/`.
5. Do not update shared memory unless the user also requests archive.
""",
}


SKILL_DESCRIPTIONS = {
    "project-archive": (
        "Archive verified project progress into repository-owned shared memory. "
        "Use when the user asks to archive, update project memory, persist progress "
        "for another agent, or archive and commit."
    ),
    "experiment-review": (
        "Review an experiment against its preregistered Gate using logs and "
        "artifacts. Use for experiment review, Gate review, failed-run diagnosis, "
        "or a request to review and archive an experiment."
    ),
    "cross-review": (
        "Run a symmetric Codex and Claude review with independent passes and "
        "evidence reconciliation. Use for cross-review, dual-agent discussion, "
        "theory review, research plans, or claim audits."
    ),
}


SKILL_TITLES = {
    "project-archive": (
        "Project Archive",
        "Archive shared Codex and Claude project memory",
    ),
    "experiment-review": (
        "Experiment Review",
        "Review experiments with cross-model evidence checks",
    ),
    "cross-review": (
        "Cross Review",
        "Run symmetric Codex and Claude research review",
    ),
}


def codex_skill(name: str) -> str:
    return f"""---
name: {name}
description: {SKILL_DESCRIPTIONS[name]}
---

# {SKILL_TITLES[name][0]}

workflow_version: 1

Read `docs/agent/workflows/{name}.md` and
`docs/agent/ARCHIVE_PROTOCOL.md` completely, then follow them. Treat repository
memory as the only source of truth and preserve unrelated worktree changes.
"""


def claude_skill(name: str) -> str:
    return f"""---
name: {name}
description: {SKILL_DESCRIPTIONS[name]}
---

# {SKILL_TITLES[name][0]}

workflow_version: 1

Read `../../../docs/agent/workflows/{name}.md` and
`../../../docs/agent/ARCHIVE_PROTOCOL.md` completely, then follow them. Treat
repository memory as the only source of truth and preserve unrelated changes.
"""


def openai_yaml(name: str) -> str:
    title, description = SKILL_TITLES[name]
    prompt = {
        "project-archive": "Use $project-archive to archive the current verified progress.",
        "experiment-review": "Use $experiment-review to review this experiment against its Gate.",
        "cross-review": "Use $cross-review to run a symmetric review of this research question.",
    }[name]
    return f"""interface:
  display_name: "{title}"
  short_description: "{description}"
  default_prompt: "{prompt}"
"""


def managed_text_files(
    spec: InstallationSpec, runtime_source: str, launcher_source: str
) -> dict[str, str]:
    files = {
        "docs/agent/ARCHIVE_PROTOCOL.md": archive_protocol(spec),
        "docs/agent/SKILL_PROTOCOL.md": skill_protocol(),
        "docs/agent/protocol.json": json.dumps(
            protocol(spec), ensure_ascii=False, indent=2
        )
        + "\n",
        "scripts/agent_archive_runtime.py": runtime_source,
        "scripts/agent_memory.py": launcher_source,
    }
    for name in workflow_names(spec.profile):
        files[f"docs/agent/workflows/{name}.md"] = WORKFLOWS[name]
        if "codex" in spec.agents:
            skill = codex_skill(name)
            metadata = openai_yaml(name)
            files[f"docs/agent/skills/codex/{name}/SKILL.md"] = skill
            files[f"docs/agent/skills/codex/{name}/agents/openai.yaml"] = metadata
            files[f".agents/skills/{name}/SKILL.md"] = skill
            files[f".agents/skills/{name}/agents/openai.yaml"] = metadata
        if "claude" in spec.agents:
            files[f".claude/skills/{name}/SKILL.md"] = claude_skill(name)
    return files
