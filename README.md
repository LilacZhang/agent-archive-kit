# agent-archive-kit

Repository-owned shared memory and conflict-safe archive transactions for
Codex and Claude.

The kit installs a small, versioned protocol into a Git project. Project facts
stay in `docs/agent/`; user-directory memory and session resume are never the
source of truth. The installed runtime is standard-library-only and continues
to work after the installer exits.

## Install from GitHub

Run a pinned release directly:

```bash
uvx --from "git+https://github.com/LilacZhang/agent-archive-kit@v0.1.0" \
  agent-archive --repo /path/to/project init \
  --profile research \
  --agents codex,claude \
  --project my-project \
  --codename first-sprint \
  --confirm
```

Or install the CLI persistently:

```bash
uv tool install "git+https://github.com/LilacZhang/agent-archive-kit@v0.1.0"
# alternatively:
pipx install "git+https://github.com/LilacZhang/agent-archive-kit@v0.1.0"
```

Every GitHub Release also contains a wheel, source distribution, portable
source zip, and `SHA256SUMS`.

## Profiles

- `core`: shared summary, active context, Decisions, and archive history.
- `research`: core plus experiment plans, Gate outcomes, Theory ledger,
  experiment reviews, and cross-review.

Both profiles can install Codex, Claude, or both adapters.

## Daily use

The target repository receives an offline runtime:

```bash
python scripts/agent_memory.py status --json
python scripts/agent_memory.py validate
python scripts/agent_memory.py archive \
  --agent codex \
  --expected-revision 0 \
  --summary "verified progress"
```

The Agent edits the semantic memory first. The runtime validates, locks,
increments the revision, writes a recovery journal, and rejects stale writers.

## Safe upgrades

```bash
uvx --from "git+https://github.com/LilacZhang/agent-archive-kit@v0.1.0" \
  agent-archive --repo /path/to/project upgrade --to 0.1.0 --confirm
```

Memory and project rules are never overwritten. Managed protocol files are
hashed; local edits stop the upgrade. `--force-managed --confirm` is explicit
and creates a repository backup first.

## Verification

```bash
agent-archive --repo /path/to/project check --strict
agent-archive --repo /path/to/project verify --mode all
```

Verification clones the current Git HEAD, checks that the installation is
tracked, exercises stale and concurrent writers, injects crash failpoints, and
checks commit isolation. The credentialed cold-start Gate is opt-in:

```bash
AGENT_ARCHIVE_E2E=1 agent-archive --repo /path/to/project verify --mode handoff
```

## Development

```bash
python -m unittest discover -s tests -v
python /path/to/skill-creator/scripts/quick_validate.py \
  path/to/generated/skill
uv build
```

