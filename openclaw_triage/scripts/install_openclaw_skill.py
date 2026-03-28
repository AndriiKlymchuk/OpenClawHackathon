#!/usr/bin/env python3
from __future__ import annotations

import argparse
import shutil
from pathlib import Path


PART2_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PART2_ROOT.parent
SOURCE_SKILL = PART2_ROOT / "skills" / "institutional-memory-triage"
TARGET_SKILL = REPO_ROOT / "skills" / "institutional-memory-triage"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install the local workspace skill used by the cron agent.")
    parser.add_argument("--mode", choices=["copy"], default="copy")
    parser.add_argument("--force", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    TARGET_SKILL.parent.mkdir(parents=True, exist_ok=True)

    if TARGET_SKILL.exists() or TARGET_SKILL.is_symlink():
        if not args.force:
            raise SystemExit(f"{TARGET_SKILL} already exists. Pass --force to replace it.")
        if TARGET_SKILL.is_symlink() or TARGET_SKILL.is_file():
            TARGET_SKILL.unlink()
        else:
            shutil.rmtree(TARGET_SKILL)

    shutil.copytree(SOURCE_SKILL, TARGET_SKILL)
    print(f"Copied skill to {TARGET_SKILL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
