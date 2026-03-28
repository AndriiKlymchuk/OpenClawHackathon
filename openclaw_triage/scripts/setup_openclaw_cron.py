#!/usr/bin/env python3
from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
from pathlib import Path


PART2_ROOT = Path(__file__).resolve().parent.parent
PROMPT_PATH = PART2_ROOT / "prompts" / "cron_triage_prompt.md"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create the OpenClaw cron job for live issue triage.")
    parser.add_argument("--name", default="Institutional Memory Triage")
    parser.add_argument("--cron", default="*/5 * * * *")
    parser.add_argument("--tz")
    parser.add_argument("--agent")
    parser.add_argument("--model")
    parser.add_argument("--thinking")
    parser.add_argument("--announce", action="store_true")
    parser.add_argument("--channel")
    parser.add_argument("--to")
    parser.add_argument("--light-context", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    prompt = PROMPT_PATH.read_text(encoding="utf-8").strip()
    openclaw_path = shutil.which("openclaw")
    command = [
        openclaw_path or "openclaw",
        "cron",
        "add",
        "--name",
        args.name,
        "--cron",
        args.cron,
        "--session",
        "isolated",
        "--message",
        prompt,
        "--no-deliver",
    ]
    if args.tz:
        command.extend(["--tz", args.tz])
    if args.agent:
        command.extend(["--agent", args.agent])
    if args.model:
        command.extend(["--model", args.model])
    if args.thinking:
        command.extend(["--thinking", args.thinking])
    if args.light_context:
        command.append("--light-context")
    if args.announce:
        command.remove("--no-deliver")
        command.append("--announce")
        if args.channel:
            command.extend(["--channel", args.channel])
        if args.to:
            command.extend(["--to", args.to])

    if args.dry_run or openclaw_path is None:
        print(shlex.join(command))
        if openclaw_path is None:
            print("OpenClaw CLI not found; printed command instead of executing it.")
        return 0

    completed = subprocess.run(command, check=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
