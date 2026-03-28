# Part 2: Live Triage Tooling

This folder contains the hackathon-ready "part 2" implementation only:

- `scripts/setup_openclaw_triage.py`: unified bootstrap for a chosen OpenClaw workspace
- `scripts/sync_server.py`: polls GitHub, stores new issues in SQLite, and indexes closed issue/PR updates into ChromaDB
- `scripts/triage_wrapper.py`: JSON CLI for OpenClaw to fetch the next triage item and mark it complete
- `skills/institutional-memory-triage`: local workspace skill source
- `prompts/cron_triage_prompt.md`: isolated cron-agent prompt
- `scripts/install_openclaw_skill.py`: copies the skill into the workspace `skills/` folder
- `scripts/setup_openclaw_cron.py`: creates the OpenClaw cron job via `openclaw cron add`
- `scripts/install_systemd_timer.py`: renders an optional Linux user-level systemd timer for the one-shot sync job

By default, the live triage runtime reads historical embeddings from
`institutional_data_collector/data/04_embedded/chroma`.

## Minimal setup

```bash
python openclaw_triage/scripts/setup_openclaw_triage.py --dry-run
```

Typical real setup:

```bash
python openclaw_triage/scripts/setup_openclaw_triage.py --install-systemd
```

By default, the setup script installs into OpenClaw's currently active
workspace. If you want to override that explicitly, pass `--workspace`.

If you want the setup to fail unless OpenClaw is already pointed at a specific
workspace, add:

```bash
python openclaw_triage/scripts/setup_openclaw_triage.py \
  --workspace ~/.openclaw/workspace \
  --require-active-workspace-match
```

## Behavior

- New open issues are queued once in SQLite for triage.
- New issues that are already closed by the time they are first seen are indexed directly into ChromaDB instead of being queued.
- Existing issues are only indexed after they are closed.
- Pull requests are indexed only when they become closed or merged.
- ChromaDB keeps only the latest snapshot per issue or PR number.
- Wrapper terminal statuses are:
  - `triaged_commented`
  - `skipped_no_context`
  - `failed_retryable`

## OpenClaw notes

- OpenClaw discovers workspace skills from `<workspace>/skills`, so the included installer copies the local skill into that location.
- Cron jobs are persisted by OpenClaw under `~/.openclaw/cron/jobs.json`; this repo ships the prompt and setup helper instead of committing OpenClaw runtime state.
- The unified setup script writes triage skill env into `~/.openclaw/openclaw.json` via `openclaw config set` instead of creating workspace `.env` files.
- By default, the unified setup script installs into OpenClaw's current default workspace.
- By default, the unified setup script does not change OpenClaw's default workspace.
- Use `--workspace` if you want to install into a different workspace than OpenClaw's current default.
- Use `--set-active-workspace` if you want the script to update OpenClaw's default workspace to the provided `--workspace`.
- Use `--require-active-workspace-match` if you want the script to fail when OpenClaw's current default workspace does not match the provided `--workspace`.

## Optional systemd timer

For Linux deployments, the recommended shape is a user-level systemd timer that runs the one-shot sync command instead of keeping `sync_server.py serve` alive permanently.

Preview the rendered units:

```bash
python openclaw_triage/scripts/install_systemd_timer.py --dry-run
```

Install the units into `~/.config/systemd/user`:

```bash
python openclaw_triage/scripts/install_systemd_timer.py
systemctl --user daemon-reload
systemctl --user enable --now openclaw-triage-sync.timer
```

The setup script now injects the same triage env directly into the unit, so no `.env` file is required. By default the timer runs every 5 minutes via `OnCalendar=*:0/5`. Override it with `--on-calendar`.
