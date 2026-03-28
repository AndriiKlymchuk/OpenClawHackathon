#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openclaw_triage.config import load_runtime_config
from openclaw_triage.sync_service import sync_forever, sync_once


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync new issues and closed issue/PR updates into SQLite + Chroma.")
    parser.add_argument("--repo")
    parser.add_argument("--github-token")
    parser.add_argument("--openai-api-key")
    parser.add_argument("--sqlite-path")
    parser.add_argument("--chroma-dir")
    parser.add_argument("--chroma-collection")
    parser.add_argument("--embedding-model")
    parser.add_argument("--openclaw-comment-author")
    parser.add_argument("--bootstrap-lookback-hours", type=int)
    parser.add_argument("--overlap-seconds", type=int)
    parser.add_argument("--poll-interval-seconds", type=int)
    parser.add_argument("--http-timeout-seconds", type=int)

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="Run one sync cycle")
    sub.add_parser("serve", help="Run sync cycles forever")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = load_runtime_config(
        {
            "repo": args.repo,
            "github_token": args.github_token,
            "openai_api_key": args.openai_api_key,
            "sqlite_path": args.sqlite_path,
            "chroma_dir": args.chroma_dir,
            "chroma_collection": args.chroma_collection,
            "embedding_model": args.embedding_model,
            "openclaw_comment_author": args.openclaw_comment_author,
            "bootstrap_lookback_hours": args.bootstrap_lookback_hours,
            "overlap_seconds": args.overlap_seconds,
            "poll_interval_seconds": args.poll_interval_seconds,
            "http_timeout_seconds": args.http_timeout_seconds,
        }
    )
    if args.command == "once":
        print(json.dumps(sync_once(config), indent=2, ensure_ascii=True))
        return 0
    sync_forever(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
