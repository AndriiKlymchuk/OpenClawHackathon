#!/usr/bin/env python3
"""
run_pipeline.py

Run the production institutional data collection pipeline end to end:

1. scrape closed issues and PRs from GitHub
2. filter thread noise
3. prepare deterministic embedding documents
4. index embeddings into ChromaDB

Progress is persisted to a pipeline state file so operators can see which step
is running, where logs live, and whether a previous run completed.

Examples:
    python institutional_data_collector/scripts/run_pipeline.py
    python institutional_data_collector/scripts/run_pipeline.py --resume
    python institutional_data_collector/scripts/run_pipeline.py --scrape-reset --index-reset
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from collector_common import (
    COLLECTOR_ENV_FILE,
    COLLECTOR_ROOT,
    DEFAULT_CHROMA_DIR,
    DEFAULT_COLLECTION,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_PIPELINE_LOG_DIR,
    DEFAULT_PIPELINE_STATE_FILE,
    DEFAULT_REPO,
    REPO_ENV_FILE,
    env_value,
    load_dotenv,
    write_json_atomic,
)


STEP_ORDER = ("scrape", "filter", "prepare", "index")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_args() -> argparse.Namespace:
    env_values = load_dotenv(COLLECTOR_ENV_FILE, REPO_ENV_FILE)

    parser = argparse.ArgumentParser(description="Run the institutional data collector pipeline.")
    parser.add_argument(
        "--repo",
        default=env_value("INSTITUTIONAL_DATA_COLLECTOR_REPO", env_values, DEFAULT_REPO),
        help="Repository to scrape in owner/repo form",
    )
    parser.add_argument(
        "--steps",
        default="scrape,filter,prepare,index",
        help="Comma-separated subset of steps to run: scrape,filter,prepare,index",
    )
    parser.add_argument("--resume", action="store_true", help="Skip steps already marked completed in the state file")
    parser.add_argument("--state-file", default=str(DEFAULT_PIPELINE_STATE_FILE))
    parser.add_argument("--log-dir", default=str(DEFAULT_PIPELINE_LOG_DIR))
    parser.add_argument("--python", default=sys.executable, help="Python interpreter used to invoke pipeline steps")
    parser.add_argument("--scrape-reset", action="store_true", help="Delete scrape outputs/progress before scraping")
    parser.add_argument("--index-reset", action="store_true", help="Reset the Chroma collection before indexing")
    parser.add_argument("--collection", default=DEFAULT_COLLECTION)
    parser.add_argument("--model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--db-dir", default=str(DEFAULT_CHROMA_DIR))
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-retries", type=int, default=5)
    parser.add_argument("--retry-base-seconds", type=float, default=2.0)
    parser.add_argument("--max-scrape-issues", type=int, help="Maximum number of issues to scrape")
    parser.add_argument("--max-scrape-prs", type=int, help="Maximum number of PRs to scrape")
    parser.add_argument("--sample", type=int)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--issue-numbers")
    parser.add_argument("--pr-numbers")
    parser.add_argument("--numbers")
    parser.add_argument("--max-items", type=int)
    return parser.parse_args()


def parse_steps(raw: str) -> list[str]:
    requested = [step.strip() for step in raw.split(",") if step.strip()]
    invalid = [step for step in requested if step not in STEP_ORDER]
    if invalid:
        raise SystemExit(f"Unknown step(s): {', '.join(invalid)}")
    if not requested:
        raise SystemExit("At least one step must be selected")
    return requested


def load_state(path: Path) -> dict:
    if not path.exists():
        return {"steps": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def ensure_step_defaults(state: dict, steps: Iterable[str]) -> None:
    state.setdefault("steps", {})
    for step in steps:
        state["steps"].setdefault(step, {"status": "pending"})


def save_state(path: Path, state: dict) -> None:
    state["last_updated"] = utc_now()
    write_json_atomic(path, state)


def build_step_commands(args: argparse.Namespace) -> dict[str, list[str]]:
    python = args.python
    scripts_dir = COLLECTOR_ROOT / "scripts"

    filter_prepare_args: list[str] = []
    for name in ("sample", "seed", "issue_numbers", "pr_numbers", "numbers", "max_items"):
        value = getattr(args, name)
        if value is None:
            continue
        cli_name = f"--{name.replace('_', '-')}"
        filter_prepare_args.extend([cli_name, str(value)])

    commands: dict[str, list[str]] = {
        "scrape": [
            python,
            str(scripts_dir / "scrape.py"),
            "--repo",
            args.repo,
        ],
        "filter": [
            python,
            str(scripts_dir / "filter_noise.py"),
        ],
        "prepare": [
            python,
            str(scripts_dir / "prepare_embeddings.py"),
            *filter_prepare_args,
        ],
        "index": [
            python,
            str(scripts_dir / "embed.py"),
            "index",
            "--collection",
            args.collection,
            "--model",
            args.model,
            "--db-dir",
            args.db_dir,
            "--batch-size",
            str(args.batch_size),
            "--workers",
            str(args.workers),
            "--max-retries",
            str(args.max_retries),
            "--retry-base-seconds",
            str(args.retry_base_seconds),
            *filter_prepare_args,
        ],
    }

    if args.scrape_reset:
        commands["scrape"].append("--reset")
    if args.max_scrape_issues is not None:
        commands["scrape"].extend(["--max-issues", str(args.max_scrape_issues)])
    if args.max_scrape_prs is not None:
        commands["scrape"].extend(["--max-prs", str(args.max_scrape_prs)])
    if args.index_reset:
        commands["index"].append("--reset")
    return commands


def run_step(command: list[str], log_path: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            command,
            cwd=str(COLLECTOR_ROOT.parent),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert process.stdout is not None
        for line in process.stdout:
            sys.stdout.write(line)
            log_file.write(line)
        return process.wait()


def main() -> int:
    args = parse_args()
    steps = parse_steps(args.steps)
    commands = build_step_commands(args)
    state_file = Path(args.state_file)
    log_dir = Path(args.log_dir)

    state = load_state(state_file)
    ensure_step_defaults(state, steps)
    state["repo"] = args.repo
    state["collector_root"] = str(COLLECTOR_ROOT)
    state["selected_steps"] = steps
    state["status"] = "running"
    state.setdefault("run_started_at", utc_now())
    save_state(state_file, state)

    for step in steps:
        step_state = state["steps"].setdefault(step, {"status": "pending"})
        if args.resume and step_state.get("status") == "completed":
            print(f"[pipeline] Skipping completed step: {step}")
            continue

        command = commands[step]
        command_text = shlex.join(command)
        log_path = log_dir / f"{step}.log"
        print(f"[pipeline] Starting {step}: {command_text}")

        step_state["status"] = "running"
        step_state["started_at"] = utc_now()
        step_state["command"] = command_text
        step_state["log_path"] = str(log_path)
        step_state["attempts"] = int(step_state.get("attempts", 0)) + 1
        state["current_step"] = step
        save_state(state_file, state)

        started = time.monotonic()
        returncode = run_step(command, log_path)
        duration_seconds = round(time.monotonic() - started, 2)

        step_state["finished_at"] = utc_now()
        step_state["duration_seconds"] = duration_seconds
        step_state["returncode"] = returncode
        if returncode != 0:
            step_state["status"] = "failed"
            state["status"] = "failed"
            state["current_step"] = step
            save_state(state_file, state)
            print(f"[pipeline] Step failed: {step} (exit {returncode})")
            print(f"[pipeline] See log: {log_path}")
            return returncode

        step_state["status"] = "completed"
        state["current_step"] = None
        save_state(state_file, state)
        print(f"[pipeline] Completed {step} in {duration_seconds:.2f}s")

    state["status"] = "completed"
    state["completed_at"] = utc_now()
    save_state(state_file, state)
    print(f"[pipeline] Pipeline completed. Progress file: {state_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
