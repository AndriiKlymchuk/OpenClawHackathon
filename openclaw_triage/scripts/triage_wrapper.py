#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openclaw_triage.config import load_runtime_config
from openclaw_triage.triage_wrapper import fetch_next_issue, mark_complete


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="JSON wrapper for OpenClaw live triage.")
    parser.add_argument("--repo")
    parser.add_argument("--github-token")
    parser.add_argument("--openai-api-key")
    parser.add_argument("--sqlite-path")
    parser.add_argument("--chroma-dir")
    parser.add_argument("--chroma-collection")
    parser.add_argument("--embedding-model")
    parser.add_argument("--openclaw-comment-author")
    parser.add_argument("--retrieval-top-k", type=int)
    parser.add_argument("--retrieval-fetch-k", type=int)
    parser.add_argument("--retrieval-max-distance", type=float)

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("next", help="Return the next pending issue with retrieval context")

    complete = sub.add_parser("complete", help="Mark triage complete with a terminal status")
    complete.add_argument("--issue-number", type=int, required=True)
    complete.add_argument("--status", required=True)
    complete.add_argument("--note")
    complete.add_argument("--comment-url")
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
            "retrieval_top_k": args.retrieval_top_k,
            "retrieval_fetch_k": args.retrieval_fetch_k,
            "retrieval_max_distance": args.retrieval_max_distance,
        }
    )
    if args.command == "next":
        print(json.dumps(fetch_next_issue(config), indent=2, ensure_ascii=True))
        return 0

    result = mark_complete(
        config,
        issue_number=args.issue_number,
        status=args.status,
        note=args.note,
        comment_url=args.comment_url,
    )
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
