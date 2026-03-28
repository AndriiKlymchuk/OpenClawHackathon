#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PROJECT_ROOT.parent
RUNTIME_DIR_NAME = "openclaw_triage"
SKILL_NAME = "institutional-memory-triage"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Unified bootstrap for OpenClaw live triage: stage runtime, install skill, configure cron, and optionally install a systemd timer."
    )
    parser.add_argument("--workspace", help="Target OpenClaw workspace directory; defaults to OpenClaw's active workspace")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--skip-cron", action="store_true")
    parser.add_argument("--skip-systemd", action="store_true")
    parser.add_argument("--set-active-workspace", action="store_true")
    parser.add_argument("--require-active-workspace-match", action="store_true")
    parser.add_argument("--cron-name", default="Institutional Memory Triage")
    parser.add_argument("--cron", default="*/5 * * * *")
    parser.add_argument("--cron-tz")
    parser.add_argument("--cron-agent")
    parser.add_argument("--cron-model")
    parser.add_argument("--cron-thinking")
    parser.add_argument("--cron-light-context", action="store_true")
    parser.add_argument("--cron-announce", action="store_true")
    parser.add_argument("--cron-channel")
    parser.add_argument("--cron-to")
    parser.add_argument("--install-systemd", action="store_true")
    parser.add_argument("--enable-systemd", action="store_true")
    parser.add_argument("--systemd-on-calendar", default="*:0/5")
    parser.add_argument("--systemd-unit-name", default="openclaw-triage-sync")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def same_path(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except FileNotFoundError:
        return a.expanduser().absolute() == b.expanduser().absolute()


def ensure_removed(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def load_dotenv_values(*paths: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for path in paths:
        if not path.exists():
            continue
        for key, value in dotenv_values(path).items():
            if not key or value is None or key in values:
                continue
            values[key] = value
    return values


def ignore_env_files(_directory: str, names: list[str]) -> set[str]:
    return {name for name in names if name == ".env" or name.startswith(".env.")}


def stage_tree(source: Path, target: Path, *, force: bool, dry_run: bool) -> str:
    if same_path(source, target):
        return f"using existing runtime at {target}"
    if target.exists() or target.is_symlink():
        if not force:
            raise SystemExit(f"{target} already exists. Pass --force to replace it.")
        if not dry_run:
            ensure_removed(target)
    if dry_run:
        return f"would copy runtime {source} -> {target} (excluding .env files)"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target, ignore=ignore_env_files)
    return f"copied runtime {source} -> {target} (excluding .env files)"


def stage_skill(source: Path, target: Path, *, force: bool, dry_run: bool) -> str:
    if same_path(source, target):
        return f"skill already in place at {target}"
    if target.exists() or target.is_symlink():
        if not force:
            raise SystemExit(f"{target} already exists. Pass --force to replace it.")
        if not dry_run:
            ensure_removed(target)
    if dry_run:
        return f"would copy skill {source} -> {target}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    return f"copied skill {source} -> {target}"


def run_command(command: list[str], *, cwd: Path, dry_run: bool) -> tuple[int, str, str]:
    if dry_run:
        return 0, shlex.join(command), ""
    completed = subprocess.run(
        command,
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=False,
    )
    return completed.returncode, completed.stdout, completed.stderr


def parse_json_output(raw: str, *, command_label: str) -> Any:
    text = raw.strip()
    if not text:
        raise SystemExit(f"{command_label} returned empty output when JSON was expected.")

    for index, char in enumerate(text):
        if char not in ('{', '[', '"'):
            continue
        candidate = text[index:]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    raise SystemExit(f"{command_label} returned non-JSON output:\n{text}")


def require_openclaw() -> str:
    openclaw_path = shutil.which("openclaw")
    if not openclaw_path:
        raise SystemExit("openclaw CLI not found in PATH")
    return openclaw_path


def configure_active_workspace(openclaw_path: str, workspace: Path, *, dry_run: bool) -> str:
    command = [
        openclaw_path,
        "config",
        "set",
        "agents.defaults.workspace",
        json.dumps(str(workspace)),
        "--strict-json",
    ]
    run_cwd = workspace if workspace.exists() else REPO_ROOT
    code, stdout, stderr = run_command(command, cwd=run_cwd, dry_run=dry_run)
    if code != 0:
        raise SystemExit(f"Failed to configure active workspace:\n{stderr or stdout}")
    return "configured OpenClaw default workspace" if not dry_run else f"would run: {stdout}"


def read_active_workspace(openclaw_path: str, *, cwd: Path) -> Path | None:
    command = [openclaw_path, "config", "get", "agents.defaults.workspace", "--json"]
    code, stdout, stderr = run_command(command, cwd=cwd, dry_run=False)
    if code != 0:
        raise SystemExit(f"Failed to read OpenClaw default workspace:\n{stderr or stdout}")
    raw = stdout.strip()
    if not raw:
        return None
    value = parse_json_output(raw, command_label="openclaw config get agents.defaults.workspace --json")
    if not value:
        return None
    return Path(str(value)).expanduser()


def require_active_workspace_match(openclaw_path: str, workspace: Path, *, dry_run: bool) -> str:
    if dry_run:
        return f"would verify OpenClaw default workspace matches {workspace}"
    active_workspace = read_active_workspace(openclaw_path, cwd=REPO_ROOT)
    if active_workspace is None:
        raise SystemExit(
            "OpenClaw default workspace is not configured. Either set it explicitly or rerun without "
            "--require-active-workspace-match."
        )
    if not same_path(active_workspace, workspace):
        raise SystemExit(
            "OpenClaw default workspace does not match the requested workspace.\n"
            f"Configured default: {active_workspace}\n"
            f"Requested workspace: {workspace}\n"
            "Rerun with --set-active-workspace to update it, or use the matching workspace path."
        )
    return f"verified OpenClaw default workspace matches {workspace}"


def resolve_workspace(openclaw_path: str, requested_workspace: str | None) -> tuple[Path, str]:
    if requested_workspace:
        workspace = Path(requested_workspace).expanduser().resolve()
        return workspace, f"using explicit workspace override {workspace}"

    active_workspace = read_active_workspace(openclaw_path, cwd=REPO_ROOT)
    if active_workspace is None:
        raise SystemExit(
            "OpenClaw default workspace is not configured. Either run OpenClaw onboarding first or "
            "pass --workspace explicitly."
        )
    return active_workspace.resolve(), f"using OpenClaw active workspace {active_workspace.resolve()}"


def first_configured(*values: str | None, allow_empty: bool = False) -> str | None:
    for value in values:
        if value is None:
            continue
        text = str(value)
        if allow_empty or text.strip():
            return text
    return None


def resolve_env_path(raw_value: str | None, *, default: Path, base: Path) -> str:
    if raw_value is None or not str(raw_value).strip():
        return str(default.expanduser().absolute())
    path = Path(str(raw_value)).expanduser()
    if not path.is_absolute():
        path = base / path
    return str(path.absolute())


def read_skill_entry(openclaw_path: str, workspace: Path) -> dict[str, Any]:
    command = [openclaw_path, "config", "get", "skills", "--json"]
    run_cwd = workspace if workspace.exists() else REPO_ROOT
    code, stdout, stderr = run_command(command, cwd=run_cwd, dry_run=False)
    if code != 0:
        failure_output = "\n".join(part for part in (stderr, stdout) if part.strip())
        if "Config path not found" in failure_output:
            return {}
        raise SystemExit(f"Failed to read OpenClaw skill config:\n{failure_output}")
    if not stdout.strip():
        return {}
    payload = parse_json_output(stdout, command_label="openclaw config get skills --json")
    if not isinstance(payload, dict):
        return {}
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        return {}
    entry = entries.get(SKILL_NAME)
    return entry if isinstance(entry, dict) else {}


def build_skill_env(openclaw_path: str, workspace: Path, runtime_root: Path) -> dict[str, str]:
    seed_env = load_dotenv_values(PROJECT_ROOT / ".env", REPO_ROOT / ".env")
    existing_entry = read_skill_entry(openclaw_path, workspace)
    existing_env = existing_entry.get("env") if isinstance(existing_entry.get("env"), dict) else {}

    def pick(key: str, *fallback_keys: str, allow_empty: bool = False, include_existing: bool = True) -> str | None:
        return first_configured(
            os.environ.get(key),
            seed_env.get(key),
            existing_env.get(key) if include_existing else None,
            *(first_configured(os.environ.get(name), seed_env.get(name), allow_empty=allow_empty) for name in fallback_keys),
            allow_empty=allow_empty,
        )

    repo = pick("OPENCLAW_TRIAGE_REPO", "GITHUB_REPOSITORY")
    github_token = pick("OPENCLAW_TRIAGE_GITHUB_TOKEN", "GITHUB_TOKEN")
    openai_api_key = pick("OPENCLAW_TRIAGE_OPENAI_API_KEY", "OPENAI_API_KEY")

    missing = [
        key for key, value in (
            ("OPENCLAW_TRIAGE_REPO", repo),
            ("OPENCLAW_TRIAGE_GITHUB_TOKEN", github_token),
            ("OPENCLAW_TRIAGE_OPENAI_API_KEY", openai_api_key),
        )
        if value is None
    ]
    if missing:
        missing_keys = ", ".join(missing)
        raise SystemExit(
            "Missing required triage configuration values. Set them in the current environment, "
            f"{PROJECT_ROOT / '.env'}, or the existing OpenClaw skill config before running setup: {missing_keys}"
        )

    skill_env: dict[str, str] = {
        "OPENCLAW_TRIAGE_REPO": repo or "",
        "OPENCLAW_TRIAGE_GITHUB_TOKEN": github_token or "",
        "OPENCLAW_TRIAGE_OPENAI_API_KEY": openai_api_key or "",
        "OPENCLAW_TRIAGE_SQLITE_PATH": resolve_env_path(
            pick("OPENCLAW_TRIAGE_SQLITE_PATH", include_existing=False),
            default=runtime_root / "state" / "live_triage.sqlite3",
            base=PROJECT_ROOT,
        ),
        "OPENCLAW_TRIAGE_CHROMA_DIR": resolve_env_path(
            pick("OPENCLAW_TRIAGE_CHROMA_DIR"),
            default=REPO_ROOT / "institutional_data_collector" / "data" / "04_embedded" / "chroma",
            base=PROJECT_ROOT,
        ),
        "OPENCLAW_TRIAGE_CHROMA_COLLECTION": pick("OPENCLAW_TRIAGE_CHROMA_COLLECTION") or "prepared_retrieval_v1",
        "OPENCLAW_TRIAGE_COMMENT_AUTHOR": pick("OPENCLAW_TRIAGE_COMMENT_AUTHOR", allow_empty=True) or "",
        "OPENCLAW_TRIAGE_MAX_DISTANCE": pick("OPENCLAW_TRIAGE_MAX_DISTANCE") or "0.62",
    }

    for key in (
        "OPENCLAW_TRIAGE_EMBEDDING_MODEL",
        "OPENCLAW_TRIAGE_TOP_K",
        "OPENCLAW_TRIAGE_FETCH_K",
        "OPENCLAW_TRIAGE_BOOTSTRAP_LOOKBACK_HOURS",
        "OPENCLAW_TRIAGE_OVERLAP_SECONDS",
        "OPENCLAW_TRIAGE_POLL_INTERVAL_SECONDS",
        "OPENCLAW_TRIAGE_HTTP_TIMEOUT_SECONDS",
        "OPENCLAW_TRIAGE_USER_AGENT",
    ):
        value = pick(key)
        if value is not None:
            skill_env[key] = value

    return skill_env


def configure_skill_entry(
    openclaw_path: str,
    workspace: Path,
    *,
    skill_env: dict[str, str],
    dry_run: bool,
) -> str:
    updates = [
        {"path": f'skills.entries["{SKILL_NAME}"].enabled', "value": True},
        {"path": f'skills.entries["{SKILL_NAME}"].env', "value": skill_env},
    ]
    command = [openclaw_path, "config", "set", "--batch-json", json.dumps(updates, ensure_ascii=True)]
    if dry_run:
        command.append("--dry-run")
    run_cwd = workspace if workspace.exists() else REPO_ROOT
    code, stdout, stderr = run_command(command, cwd=run_cwd, dry_run=False)
    if code != 0:
        raise SystemExit(f"Failed to configure OpenClaw skill env:\n{stderr or stdout}")
    if dry_run:
        return stdout.strip() or "validated OpenClaw skill env updates"
    return f"configured OpenClaw skill env for {SKILL_NAME}"


def write_workspace_prompt(workspace: Path, runtime_root: Path, *, dry_run: bool) -> tuple[Path, str]:
    prompt_dir = workspace / ".openclaw-triage"
    prompt_path = prompt_dir / "cron_triage_prompt.generated.md"
    wrapper = runtime_root / "scripts" / "triage_wrapper.py"
    canonical_prompt = PROJECT_ROOT / "prompts" / "cron_triage_prompt.md"
    prompt = canonical_prompt.read_text(encoding="utf-8").replace(
        "openclaw_triage/scripts/triage_wrapper.py", str(wrapper),
    )
    if dry_run:
        return prompt_path, f"would write generated cron prompt to {prompt_path}"
    prompt_dir.mkdir(parents=True, exist_ok=True)
    prompt_path.write_text(prompt, encoding="utf-8")
    return prompt_path, f"wrote generated cron prompt to {prompt_path}"


def install_cron_job(
    openclaw_path: str,
    workspace: Path,
    prompt_path: Path,
    args: argparse.Namespace,
    *,
    dry_run: bool,
) -> str:
    prompt = prompt_path.read_text(encoding="utf-8") if not dry_run else prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else ""
    if dry_run and not prompt:
        prompt = f"(generated at {prompt_path} during real run)"
    command = [
        openclaw_path,
        "cron",
        "add",
        "--name",
        args.cron_name,
        "--cron",
        args.cron,
        "--session",
        "isolated",
        "--message",
        prompt,
        "--no-deliver",
    ]
    if args.cron_tz:
        command.extend(["--tz", args.cron_tz])
    if args.cron_agent:
        command.extend(["--agent", args.cron_agent])
    if args.cron_model:
        command.extend(["--model", args.cron_model])
    if args.cron_thinking:
        command.extend(["--thinking", args.cron_thinking])
    if args.cron_light_context:
        command.append("--light-context")
    if args.cron_announce:
        command.remove("--no-deliver")
        command.append("--announce")
        if args.cron_channel:
            command.extend(["--channel", args.cron_channel])
        if args.cron_to:
            command.extend(["--to", args.cron_to])
    code, stdout, stderr = run_command(command, cwd=workspace, dry_run=dry_run)
    if code != 0:
        raise SystemExit(f"Failed to create cron job:\n{stderr or stdout}")
    return f"created cron job {args.cron_name}" if not dry_run else f"would run: {stdout}"


def main() -> int:
    args = parse_args()
    if args.set_active_workspace and args.require_active_workspace_match:
        raise SystemExit("Choose either --set-active-workspace or --require-active-workspace-match, not both.")
    openclaw_path = require_openclaw()
    workspace, workspace_resolution = resolve_workspace(openclaw_path, args.workspace)
    if not args.dry_run:
        workspace.mkdir(parents=True, exist_ok=True)

    runtime_root = workspace / RUNTIME_DIR_NAME
    skill_target = workspace / "skills" / SKILL_NAME
    source_skill = PROJECT_ROOT / "skills" / SKILL_NAME
    actions: list[str] = []

    actions.append(
        stage_tree(PROJECT_ROOT, runtime_root, force=args.force, dry_run=args.dry_run)
    )
    actions.append(
        stage_skill(source_skill, skill_target, force=args.force, dry_run=args.dry_run)
    )

    skill_env = build_skill_env(openclaw_path, workspace, runtime_root)
    actions.append(configure_skill_entry(openclaw_path, workspace, skill_env=skill_env, dry_run=args.dry_run))

    prompt_path, prompt_msg = write_workspace_prompt(workspace, runtime_root, dry_run=args.dry_run)
    actions.append(prompt_msg)

    actions.append(workspace_resolution)

    if not args.skip_cron and not args.cron_agent:
        if args.set_active_workspace:
            actions.append(configure_active_workspace(openclaw_path, workspace, dry_run=args.dry_run))
        elif args.require_active_workspace_match:
            actions.append(require_active_workspace_match(openclaw_path, workspace, dry_run=args.dry_run))

    if not args.skip_cron:
        actions.append(install_cron_job(openclaw_path, workspace, prompt_path, args, dry_run=args.dry_run))

    if args.install_systemd and not args.skip_systemd:
        # install_systemd_timer.py already has a dry-run mode that prints the generated units.
        installer = PROJECT_ROOT / "scripts" / "install_systemd_timer.py"
        command = [
            sys.executable,
            str(installer),
            "--working-directory",
            str(workspace),
            "--python-bin",
            sys.executable,
            "--unit-name",
            args.systemd_unit_name,
            "--on-calendar",
            args.systemd_on_calendar,
        ]
        for key, value in skill_env.items():
            command.extend(["--set-env", f"{key}={value}"])
        if args.enable_systemd:
            command.append("--enable")
        if args.dry_run:
            command.append("--dry-run")
        run_cwd = workspace if workspace.exists() else REPO_ROOT
        code, stdout, stderr = run_command(command, cwd=run_cwd, dry_run=False)
        if code != 0:
            raise SystemExit(f"Failed to install systemd timer:\n{stderr or stdout}")
        actions.append(stdout.strip())

    print(json.dumps({"workspace": str(workspace), "actions": actions}, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
