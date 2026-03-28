#!/usr/bin/env python3
"""
embed.py

Embed prepared issue/PR records into a local ChromaDB collection using
OpenAI embeddings, then query the same collection for retrieval testing.

Examples:
    python institutional_data_collector/scripts/embed.py index --sample 20 --reset
    python institutional_data_collector/scripts/embed.py index --issue-numbers 3201,7649 --pr-numbers 7480,9344
    python institutional_data_collector/scripts/embed.py query --text "Matrix bot cannot verify itself in E2EE rooms"
"""

from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import os
import random
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

try:
    import sqlite3  # noqa: F401
except ModuleNotFoundError:
    import pysqlite3 as sqlite3  # type: ignore
    sys.modules["sqlite3"] = sqlite3

import chromadb

from collector_common import (
    COLLECTOR_ENV_FILE,
    DEFAULT_CHROMA_DIR,
    DEFAULT_COLLECTION,
    DEFAULT_EMBEDDING_MODEL,
    PREPARED_EMBEDDINGS_DIR,
    REPO_ENV_FILE,
    env_value,
    load_dotenv,
    write_json_atomic,
)


ENV_VALUES = load_dotenv(COLLECTOR_ENV_FILE, REPO_ENV_FILE)
DEFAULT_INPUT_DIR = PREPARED_EMBEDDINGS_DIR
DEFAULT_DB_DIR = Path(env_value("INSTITUTIONAL_DATA_COLLECTOR_CHROMA_DIR", ENV_VALUES, str(DEFAULT_CHROMA_DIR)) or DEFAULT_CHROMA_DIR)
OPENAI_URL = "https://api.openai.com/v1/embeddings"
DEFAULT_MODEL = env_value("INSTITUTIONAL_DATA_COLLECTOR_EMBEDDING_MODEL", ENV_VALUES, DEFAULT_EMBEDDING_MODEL) or DEFAULT_EMBEDDING_MODEL
DEFAULT_COLLECTION_NAME = (
    env_value("INSTITUTIONAL_DATA_COLLECTOR_CHROMA_COLLECTION", ENV_VALUES, DEFAULT_COLLECTION) or DEFAULT_COLLECTION
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    index = sub.add_parser("index")
    add_common_index_args(index)
    index.add_argument("--db-dir", default=str(DEFAULT_DB_DIR))
    index.add_argument("--collection", default=DEFAULT_COLLECTION_NAME)
    index.add_argument("--model", default=DEFAULT_MODEL)
    index.add_argument("--batch-size", type=int, default=64)
    index.add_argument("--workers", type=int, default=4)
    index.add_argument("--max-retries", type=int, default=5)
    index.add_argument("--retry-base-seconds", type=float, default=2.0)
    index.add_argument("--reset", action="store_true")
    index.add_argument("--dry-run", action="store_true")

    query = sub.add_parser("query")
    query.add_argument("--db-dir", default=str(DEFAULT_DB_DIR))
    query.add_argument("--collection", default=DEFAULT_COLLECTION_NAME)
    query.add_argument("--model", default=DEFAULT_MODEL)
    query.add_argument("--text", required=True)
    query.add_argument("--top-k", type=int, default=5)

    return parser.parse_args()


def add_common_index_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input-dir", default=str(DEFAULT_INPUT_DIR))
    parser.add_argument("--issues-only", action="store_true")
    parser.add_argument("--prs-only", action="store_true")
    parser.add_argument("--sample", type=int)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--issue-numbers")
    parser.add_argument("--pr-numbers")
    parser.add_argument("--numbers")
    parser.add_argument("--max-items", type=int)


def parse_number_csv(text: str | None) -> set[int]:
    if not text:
        return set()
    return {int(part.strip()) for part in text.split(",") if part.strip()}


def load_env_key() -> str:
    key = env_value(
        ["INSTITUTIONAL_DATA_COLLECTOR_OPENAI_API_KEY", "OPENAI_API_KEY"],
        ENV_VALUES,
    )
    if key:
        return key
    raise SystemExit(
        "Missing OpenAI API key. Set INSTITUTIONAL_DATA_COLLECTOR_OPENAI_API_KEY or OPENAI_API_KEY."
    )


def load_items(path: Path, item_type: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    items: list[dict[str, Any]] = []
    with path.open() as f:
        for line in f:
            obj = json.loads(line)
            obj["type"] = item_type
            items.append(obj)
    return items


def select_items(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.issues_only and args.prs_only:
        raise SystemExit("Cannot use --issues-only and --prs-only together")

    input_dir = Path(args.input_dir)
    items: list[dict[str, Any]] = []
    if not args.prs_only:
        items.extend(load_items(input_dir / "issues.jsonl", "issue"))
    if not args.issues_only:
        items.extend(load_items(input_dir / "prs.jsonl", "pr"))

    both_numbers = parse_number_csv(args.numbers)
    issue_numbers = both_numbers | parse_number_csv(args.issue_numbers)
    pr_numbers = both_numbers | parse_number_csv(args.pr_numbers)
    issue_numbers_active = bool(both_numbers or args.issue_numbers)
    pr_numbers_active = bool(both_numbers or args.pr_numbers)

    selected: list[dict[str, Any]] = []
    for item in items:
        if item["type"] == "issue":
            if pr_numbers_active and not issue_numbers_active:
                continue
            if issue_numbers_active and item["number"] not in issue_numbers:
                continue
        else:
            if issue_numbers_active and not pr_numbers_active:
                continue
            if pr_numbers_active and item["number"] not in pr_numbers:
                continue
        selected.append(item)

    selected.sort(key=lambda x: (x["type"], x["number"]))
    if args.sample is not None and len(selected) > args.sample:
        rng = random.Random(args.seed)
        selected = rng.sample(selected, args.sample)
        selected.sort(key=lambda x: (x["type"], x["number"]))
    if args.max_items is not None:
        selected = selected[: args.max_items]
    return selected


def collection_id(item: dict[str, Any]) -> str:
    return f"{item['type']}:{item['number']}"


def to_metadata(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": item["type"],
        "number": int(item["number"]),
        "html_url": item.get("html_url") or "",
        "title": item.get("title") or "",
        "state_reason": item.get("state_reason") or "",
        "merged": bool(item.get("merged")) if item["type"] == "pr" else False,
        "source_bucket": item.get("source_bucket") or "",
        "comment_count": int(item.get("comment_count") or 0),
        "review_count": int(item.get("review_count") or 0),
        "has_maintainer_comment": bool(item.get("has_maintainer_comment")),
        "labels": ", ".join(item.get("labels") or []),
    }


def embed_texts(api_key: str, model: str, texts: list[str]) -> list[list[float]]:
    payload = {"model": model, "input": texts}
    req = urllib.request.Request(
        OPENAI_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as response:
        obj = json.loads(response.read().decode("utf-8"))
    data = obj.get("data") or []
    return [entry["embedding"] for entry in data]


def chunked(seq: list[Any], size: int) -> list[list[Any]]:
    return [seq[i : i + size] for i in range(0, len(seq), size)]


def ensure_db_dir(db_dir: Path, reset: bool) -> None:
    if reset and db_dir.exists():
        shutil.rmtree(db_dir)
    db_dir.mkdir(parents=True, exist_ok=True)


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=True) + "\n")


def load_progress(path: Path) -> set[str]:
    if not path.exists():
        return set()
    raw = json.loads(path.read_text())
    return set(raw.get("done_ids", []))


def save_progress(path: Path, done_ids: set[str]) -> None:
    write_json_atomic(path, {"done_ids": sorted(done_ids)})


def _retry_delay(attempt: int, exc: Exception, base_seconds: float) -> float:
    if isinstance(exc, urllib.error.HTTPError):
        retry_after = exc.headers.get("retry-after") if exc.headers else None
        if retry_after:
            try:
                return max(float(retry_after), base_seconds)
            except ValueError:
                pass
    return base_seconds * (2 ** attempt)


def embed_texts_with_retry(
    api_key: str,
    model: str,
    texts: list[str],
    max_retries: int,
    retry_base_seconds: float,
) -> list[list[float]]:
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return embed_texts(api_key, model, texts)
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code == 429 or 500 <= exc.code < 600:
                if attempt < max_retries:
                    time.sleep(_retry_delay(attempt, exc, retry_base_seconds))
                    continue
            raise
        except (urllib.error.URLError, http.client.RemoteDisconnected) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(_retry_delay(attempt, exc, retry_base_seconds))
                continue
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("Embedding retry loop exited unexpectedly")


def process_batch(
    batch: list[dict[str, Any]],
    api_key: str,
    model: str,
    max_retries: int,
    retry_base_seconds: float,
) -> dict[str, Any]:
    texts = [entry["text"] for entry in batch]
    embeddings = embed_texts_with_retry(
        api_key=api_key,
        model=model,
        texts=texts,
        max_retries=max_retries,
        retry_base_seconds=retry_base_seconds,
    )
    return {"batch": batch, "embeddings": embeddings}


def run_index(args: argparse.Namespace) -> int:
    items = select_items(args)
    if not items:
        print("No matching prepared records selected.")
        return 0
    print(f"Selected {len(items)} prepared records")
    for item in items[:20]:
        print(f"{item['type']:>5} #{item['number']:<6} {(item.get('title') or '')[:100]}")

    if args.dry_run:
        return 0

    api_key = load_env_key()
    db_dir = Path(args.db_dir)
    ensure_db_dir(db_dir, args.reset)
    progress_path = db_dir / f"{args.collection}_progress.json"
    errors_path = db_dir / f"{args.collection}_errors.jsonl"
    if args.reset and progress_path.exists():
        progress_path.unlink()
    if args.reset and errors_path.exists():
        errors_path.unlink()
    done_ids = load_progress(progress_path)
    client = chromadb.PersistentClient(path=str(db_dir))
    if args.reset:
        try:
            client.delete_collection(args.collection)
        except Exception:
            pass
    collection = client.get_or_create_collection(name=args.collection, metadata={"hnsw:space": "cosine"})

    texts = [(item.get("embedding_text") or "").strip() for item in items]
    ids = [collection_id(item) for item in items]
    metadatas = [to_metadata(item) for item in items]
    pending: list[dict[str, Any]] = []
    for idx, text in enumerate(texts):
        if not text:
            continue
        if ids[idx] in done_ids:
            continue
        pending.append(
            {
                "idx": idx,
                "id": ids[idx],
                "text": text,
                "metadata": metadatas[idx],
            }
        )
    if not pending:
        print("No pending prepared records selected.")
        return 0

    print(f"Pending embeddings: {len(pending)} (already done: {len(done_ids)})")
    batches = chunked(pending, args.batch_size)
    if not batches:
        print("Selected items have no embedding_text.")
        return 1

    completed = 0
    failed_batches = 0
    workers = max(1, args.workers)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {
            executor.submit(
                process_batch,
                batch,
                api_key,
                args.model,
                args.max_retries,
                args.retry_base_seconds,
            ): batch
            for batch in batches
        }
        for future in concurrent.futures.as_completed(future_map):
            batch = future_map[future]
            try:
                result = future.result()
            except Exception as exc:
                failed_batches += 1
                append_jsonl(
                    errors_path,
                    {
                        "error": f"{exc.__class__.__name__}: {exc}",
                        "batch_size": len(batch),
                        "ids": [entry["id"] for entry in batch],
                    },
                )
                print(
                    f"Batch failed ({failed_batches} failures so far), logged to {errors_path.name}: "
                    f"{batch[0]['id']}..{batch[-1]['id']}"
                )
                continue
            batch = result["batch"]
            embeddings = result["embeddings"]
            collection.upsert(
                ids=[entry["id"] for entry in batch],
                documents=[entry["text"] for entry in batch],
                metadatas=[entry["metadata"] for entry in batch],
                embeddings=embeddings,
            )
            for entry in batch:
                done_ids.add(entry["id"])
            save_progress(progress_path, done_ids)
            completed += len(batch)
            print(f"Indexed {completed}/{len(pending)}")

    if failed_batches:
        print(
            f"Done with failures. Indexed {completed} records into {db_dir} "
            f"collection={args.collection}; failed batches={failed_batches}"
        )
        print(f"See {errors_path}")
        return 1

    print(f"Done. Indexed {completed} records into {db_dir} collection={args.collection}")
    return 0


def run_query(args: argparse.Namespace) -> int:
    api_key = load_env_key()
    client = chromadb.PersistentClient(path=str(Path(args.db_dir)))
    collection = client.get_collection(args.collection)
    embedding = embed_texts(api_key, args.model, [args.text])[0]
    result = collection.query(query_embeddings=[embedding], n_results=args.top_k)
    ids = result.get("ids", [[]])[0]
    docs = result.get("documents", [[]])[0]
    metas = result.get("metadatas", [[]])[0]
    distances = result.get("distances", [[]])[0]

    print(f"Query: {args.text}\n")
    for idx, doc_id in enumerate(ids, start=1):
        meta = metas[idx - 1] or {}
        distance = distances[idx - 1] if idx - 1 < len(distances) else None
        print(f"{idx}. {doc_id}  distance={distance}")
        print(f"   {meta.get('type')} #{meta.get('number')}  {meta.get('title')}")
        print(f"   {meta.get('html_url')}")
        snippet = (docs[idx - 1] or "").replace("\n", " ")
        print(f"   {snippet[:220]}")
        print()
    return 0


def main() -> int:
    args = parse_args()
    if args.command == "index":
        return run_index(args)
    if args.command == "query":
        return run_query(args)
    raise SystemExit(f"Unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
