#!/usr/bin/env python3
"""
scrape.py — GraphQL-based resumable GitHub scraper for a configured repository

Fetches all closed issues and PRs with their comments and reviews using a
single GraphQL query per batch.

Usage:
    python institutional_data_collector/scripts/scrape.py

Resume after interruption:
    Same command. Already-fetched items are skipped via progress.json.
    If a graphql_cursor_* is stored, that pass jumps directly to it.
    If not (e.g. first run after scrape.py), scans from the start using
    the done-sets to skip — adds ~5-10 min overhead on the first run only.

Rate limit: GitHub GraphQL uses a separate 5,000 points/hour budget
(independent of the REST 5,000 req/hour used by scrape.py).
"""

import argparse
import json
import os
import sys
import time
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests

from collector_common import (
    COLLECTOR_ENV_FILE,
    DEFAULT_REPO,
    REPO_ENV_FILE,
    SCRAPED_DIR,
    env_value,
    load_dotenv,
    split_repo_slug,
)

# ── Configuration ─────────────────────────────────────────────────────────────

ENV_VALUES = load_dotenv(COLLECTOR_ENV_FILE, REPO_ENV_FILE)
DEFAULT_REPO_SLUG = env_value("INSTITUTIONAL_DATA_COLLECTOR_REPO", ENV_VALUES, DEFAULT_REPO) or DEFAULT_REPO
REPO_OWNER, REPO_NAME = split_repo_slug(DEFAULT_REPO_SLUG)
GQL_URL       = "https://api.github.com/graphql"
DATA_DIR      = SCRAPED_DIR
ISSUES_OUT    = DATA_DIR / "issues.jsonl"
PRS_OUT       = DATA_DIR / "prs.jsonl"
PROGRESS_FILE = DATA_DIR / "progress.json"

BATCH_SIZE        = 25   # issues/PRs per query — keeps query complexity manageable
COMMENT_PAGE_SIZE = 100  # comments per page (GraphQL max is 100)
REVIEW_PAGE_SIZE  = 100  # reviews per page
LABEL_PAGE_SIZE   = 20   # labels per item

RATE_LIMIT_BUFFER = 50   # pause when fewer than this many points remain
MIN_REQUEST_GAP   = 0.1  # seconds between queries (polite minimum)
SAVE_INTERVAL     = 10   # save progress every N batches
LOG_INTERVAL      = 5    # log status every N batches


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scrape closed issues and PRs into collector JSONL.")
    parser.add_argument("--repo", default=DEFAULT_REPO_SLUG, help="Repository to scrape in owner/repo form")
    parser.add_argument(
        "--github-token",
        default=env_value(
            ["INSTITUTIONAL_DATA_COLLECTOR_GITHUB_TOKEN", "GITHUB_TOKEN"],
            ENV_VALUES,
        ),
        help="GitHub token override",
    )
    parser.add_argument("--output-dir", default=str(SCRAPED_DIR), help="Directory for scraped outputs")
    parser.add_argument("--reset", action="store_true", help="Delete scraped outputs/progress before scraping")
    parser.add_argument("--max-issues", type=int, help="Maximum number of issues to write before stopping")
    parser.add_argument("--max-prs", type=int, help="Maximum number of PRs to write before stopping")
    return parser.parse_args()

# ── Graceful shutdown ─────────────────────────────────────────────────────────

_shutdown = threading.Event()

def _install_signal_handler():
    def _handle(_sig, _frame):
        if _shutdown.is_set():
            print("\nForce exit.", file=sys.stderr)
            sys.exit(1)
        print("\n[interrupt] Finishing current batch then saving progress...", file=sys.stderr)
        _shutdown.set()
    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)

# ── GitHub GraphQL client ─────────────────────────────────────────────────────

class GH:
    """Thin wrapper around requests.Session for GitHub GraphQL queries."""

    def __init__(self, token: str):
        self._s = requests.Session()
        self._s.headers.update({
            "Authorization":        f"Bearer {token}",
            "Content-Type":         "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent":           "institutional-memory-scraper-gql/1.0",
        })
        self._last_ts = 0.0

    def query(self, gql: str, variables: dict = None, max_retries: int = 7) -> dict | None:
        """Execute a GraphQL query. Returns parsed response dict or None on failure."""
        payload = {"query": gql}
        if variables:
            payload["variables"] = variables

        for attempt in range(max_retries):
            if _shutdown.is_set():
                return None

            # Enforce minimum spacing between requests
            gap = time.monotonic() - self._last_ts
            if gap < MIN_REQUEST_GAP:
                time.sleep(MIN_REQUEST_GAP - gap)

            try:
                r = self._s.post(GQL_URL, json=payload, timeout=30)
                self._last_ts = time.monotonic()
            except requests.exceptions.Timeout:
                _sleep(10 * (attempt + 1), f"timeout (attempt {attempt + 1})")
                continue
            except requests.exceptions.ConnectionError as exc:
                _sleep(15 * (attempt + 1), f"connection error: {exc}")
                continue

            if r.status_code == 200:
                data = r.json()
                # GraphQL errors are 200 HTTP with an "errors" key
                if "errors" in data:
                    for err in data["errors"]:
                        if err.get("type") == "RATE_LIMITED":
                            _sleep(65, "GraphQL RATE_LIMITED error")
                            break
                    else:
                        print(f"  [gql error] {data['errors']}", file=sys.stderr)
                        return None
                    continue
                return data

            if r.status_code in (429, 403):
                retry_after = int(r.headers.get("Retry-After", 65))
                _sleep(retry_after + 5, f"rate limited ({r.status_code})")
                continue

            if r.status_code in (500, 502, 503, 504):
                _sleep(min(2 ** attempt * 5, 300), f"server error {r.status_code}")
                continue

            print(f"  [skip] HTTP {r.status_code}: {r.text[:120]}", file=sys.stderr)
            return None

        print("  [give up] exhausted retries on GraphQL query", file=sys.stderr)
        return None

    def check_rate_limit(self, rl: dict | None):
        """Block until the rate limit resets if we're running low on points."""
        if not rl or rl.get("remaining", 9999) >= RATE_LIMIT_BUFFER:
            return
        remaining = rl["remaining"]
        reset_at  = rl.get("resetAt", "")
        try:
            reset_ts = datetime.fromisoformat(reset_at.replace("Z", "+00:00"))
            wait     = (reset_ts - datetime.now(timezone.utc)).total_seconds() + 5
            wait     = max(wait, 5)
        except Exception:
            wait = 65
        _sleep(wait, f"rate limit low ({remaining} points remaining, cost/query={rl.get('cost','?')})")

# ── GraphQL query templates ───────────────────────────────────────────────────

_COMMENT_NODES = f"""
            nodes {{
              databaseId
              author {{ login }}
              authorAssociation
              createdAt
              body
            }}
            pageInfo {{ hasNextPage endCursor }}"""

_ISSUES_QUERY = f"""
query($owner: String!, $name: String!, $cursor: String) {{
  repository(owner: $owner, name: $name) {{
    issues(
      first: {BATCH_SIZE}
      states: CLOSED
      orderBy: {{field: CREATED_AT, direction: ASC}}
      after: $cursor
    ) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        number
        id
        title
        body
        state
        stateReason
        author {{ login }}
        authorAssociation
        labels(first: {LABEL_PAGE_SIZE}) {{ nodes {{ name }} }}
        createdAt
        closedAt
        url
        comments(first: {COMMENT_PAGE_SIZE}) {{
          totalCount{_COMMENT_NODES}
        }}
      }}
    }}
  }}
  rateLimit {{ cost remaining resetAt }}
}}"""

_PRS_QUERY = f"""
query($owner: String!, $name: String!, $cursor: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(
      first: {BATCH_SIZE}
      states: [CLOSED, MERGED]
      orderBy: {{field: CREATED_AT, direction: ASC}}
      after: $cursor
    ) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        number
        id
        title
        body
        state
        merged
        mergedAt
        author {{ login }}
        authorAssociation
        mergedBy {{ login }}
        labels(first: {LABEL_PAGE_SIZE}) {{ nodes {{ name }} }}
        createdAt
        closedAt
        url
        comments(first: {COMMENT_PAGE_SIZE}) {{
          totalCount{_COMMENT_NODES}
        }}
        reviews(first: {REVIEW_PAGE_SIZE}) {{
          nodes {{
            author {{ login }}
            state
            body
            submittedAt
          }}
          pageInfo {{ hasNextPage endCursor }}
        }}
      }}
    }}
  }}
  rateLimit {{ cost remaining resetAt }}
}}"""

# Inner pagination queries — used when a single item has >100 comments/reviews
_MORE_ISSUE_COMMENTS = """
query($id: ID!, $cursor: String) {
  node(id: $id) {
    ... on Issue {
      comments(first: 100, after: $cursor) {
        nodes {
          databaseId
          author { login }
          authorAssociation
          createdAt
          body
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
  rateLimit { cost remaining resetAt }
}"""

_MORE_PR_COMMENTS = """
query($id: ID!, $cursor: String) {
  node(id: $id) {
    ... on PullRequest {
      comments(first: 100, after: $cursor) {
        nodes {
          databaseId
          author { login }
          authorAssociation
          createdAt
          body
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
  rateLimit { cost remaining resetAt }
}"""

_MORE_PR_REVIEWS = """
query($id: ID!, $cursor: String) {
  node(id: $id) {
    ... on PullRequest {
      reviews(first: 100, after: $cursor) {
        nodes {
          author { login }
          state
          body
          submittedAt
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
  rateLimit { cost remaining resetAt }
}"""

# ── Field stripping ───────────────────────────────────────────────────────────

def _strip_comment(c: dict) -> dict:
    return {
        "id":                 c["databaseId"],
        "author":             c["author"]["login"] if c.get("author") else None,
        "author_association": c.get("authorAssociation"),
        "created_at":         c.get("createdAt"),
        "body":               (c.get("body") or "").strip(),
    }

def _strip_review(rv: dict) -> dict:
    return {
        "author":       rv["author"]["login"] if rv.get("author") else None,
        "state":        rv.get("state"),
        "body":         (rv.get("body") or "").strip(),
        "submitted_at": rv.get("submittedAt"),
    }

def _build_issue(node: dict, comments: list) -> dict:
    state_reason = node.get("stateReason")
    return {
        "number":             node["number"],
        "type":               "issue",
        "title":              node.get("title") or "",
        "body":               (node.get("body") or "").strip(),
        "state":              (node.get("state") or "").lower(),
        # GraphQL returns NOT_PLANNED; .lower() gives not_planned — matches REST
        "state_reason":       state_reason.lower() if state_reason else None,
        "author":             node["author"]["login"] if node.get("author") else None,
        "author_association": node.get("authorAssociation"),
        # GraphQL Issue type has no closedBy field — always null
        "closed_by":          None,
        "labels":             [lb["name"] for lb in node.get("labels", {}).get("nodes", [])],
        "created_at":         node.get("createdAt"),
        "closed_at":          node.get("closedAt"),
        "comment_count":      node["comments"]["totalCount"],
        "html_url":           node.get("url"),
        "comments":           comments,
    }

def _build_pr(node: dict, comments: list, reviews: list) -> dict:
    # GraphQL merged PRs have state=MERGED; normalize to "closed" to match REST output
    state = "closed" if node.get("merged") else (node.get("state") or "").lower()
    # GraphQL PullRequest has no closedBy field; use mergedBy for merged PRs
    closed_by = None
    if node.get("merged") and node.get("mergedBy"):
        closed_by = node["mergedBy"]["login"]
    return {
        "number":             node["number"],
        "type":               "pr",
        "title":              node.get("title") or "",
        "body":               (node.get("body") or "").strip(),
        "state":              state,
        "merged":             node.get("merged", False),
        "author":             node["author"]["login"] if node.get("author") else None,
        "author_association": node.get("authorAssociation"),
        "closed_by":          closed_by,
        "labels":             [lb["name"] for lb in node.get("labels", {}).get("nodes", [])],
        "created_at":         node.get("createdAt"),
        "closed_at":          node.get("closedAt"),
        "merged_at":          node.get("mergedAt"),
        "html_url":           node.get("url"),
        "comments":           comments,
        "reviews":            reviews,
    }

# ── Inner pagination helpers ──────────────────────────────────────────────────

def _fetch_extra_comments(gh: GH, node_id: str, cursor: str, kind: str) -> list[dict]:
    """Fetch comment pages beyond the first 100 for a single issue or PR."""
    gql    = _MORE_ISSUE_COMMENTS if kind == "issue" else _MORE_PR_COMMENTS
    result = []
    while cursor and not _shutdown.is_set():
        resp = gh.query(gql, {"id": node_id, "cursor": cursor})
        if not resp:
            break
        conn = resp.get("data", {}).get("node", {}).get("comments", {})
        gh.check_rate_limit(resp.get("data", {}).get("rateLimit"))
        for c in conn.get("nodes", []):
            result.append(_strip_comment(c))
        pi     = conn.get("pageInfo", {})
        cursor = pi.get("endCursor") if pi.get("hasNextPage") else None
    return result

def _fetch_extra_reviews(gh: GH, node_id: str, cursor: str) -> list[dict]:
    """Fetch review pages beyond the first 100 for a single PR."""
    result = []
    while cursor and not _shutdown.is_set():
        resp = gh.query(_MORE_PR_REVIEWS, {"id": node_id, "cursor": cursor})
        if not resp:
            break
        conn = resp.get("data", {}).get("node", {}).get("reviews", {})
        gh.check_rate_limit(resp.get("data", {}).get("rateLimit"))
        for rv in conn.get("nodes", []):
            result.append(rv)  # raw; filtered + stripped below
        pi     = conn.get("pageInfo", {})
        cursor = pi.get("endCursor") if pi.get("hasNextPage") else None
    return result

# ── Progress persistence ──────────────────────────────────────────────────────

def load_progress() -> tuple[set[int], set[int], str | None, str | None]:
    if not PROGRESS_FILE.exists():
        return set(), set(), None, None
    try:
        with PROGRESS_FILE.open() as f:
            d = json.load(f)
        return (
            set(d.get("issues_done", [])),
            set(d.get("prs_done", [])),
            d.get("graphql_cursor_issues"),   # None if running after scrape.py
            d.get("graphql_cursor_prs"),
        )
    except (json.JSONDecodeError, KeyError) as exc:
        print(f"[warn] progress.json unreadable ({exc}), starting fresh", file=sys.stderr)
        return set(), set(), None, None

def save_progress(
    issues_done:    set[int],
    prs_done:       set[int],
    cursor_issues:  str | None,
    cursor_prs:     str | None,
):
    """Atomic write so an interrupted save never corrupts state."""
    tmp  = PROGRESS_FILE.with_suffix(".tmp")
    data = {
        "issues_done":  sorted(issues_done),
        "prs_done":     sorted(prs_done),
        "last_updated": datetime.now(timezone.utc).isoformat(),
        "counts":       {"issues": len(issues_done), "prs": len(prs_done)},
    }
    if cursor_issues is not None:
        data["graphql_cursor_issues"] = cursor_issues
    if cursor_prs is not None:
        data["graphql_cursor_prs"] = cursor_prs
    with tmp.open("w") as f:
        json.dump(data, f, indent=2)
    tmp.replace(PROGRESS_FILE)

# ── Helpers ───────────────────────────────────────────────────────────────────

def _sleep(secs: float, reason: str):
    print(f"  [wait {secs:.0f}s] {reason}", file=sys.stderr)
    time.sleep(secs)

def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S")

# ── Scraping passes ───────────────────────────────────────────────────────────

def _scrape_pass(
    gh:          GH,
    query:       str,
    conn_key:    str,          # "issues" or "pullRequests"
    done_set:    set[int],
    out_file,
    start_cursor: str | None,
    build_fn,                  # _build_issue or _build_pr
    kind:        str,          # "issue" or "pr"
    issues_done: set[int],     # both sets for save_progress
    prs_done:    set[int],
    cursor_other: str | None,  # the other pass's cursor (unchanged here)
    session:     dict,
    max_items:   int | None,
) -> str | None:
    """
    Generic pagination loop for one pass (issues or PRs).
    Returns the final cursor (None if the pass completed fully).
    On shutdown mid-batch, returns the cursor that fetched the interrupted
    batch so it is re-fetched on restart; already-done items are skipped
    by the done_set check, preventing any data loss.
    """
    cursor      = start_cursor
    batch_count = 0

    while not _shutdown.is_set():
        if max_items is not None and len(done_set) >= max_items:
            print(f"[{_ts()}] {kind.capitalize()}s: reached configured limit ({len(done_set):,}/{max_items:,}).")
            return cursor

        prev_cursor = cursor  # cursor used to fetch this batch; kept for interrupt recovery
        resp = gh.query(
            query,
            {"owner": REPO_OWNER, "name": REPO_NAME, "cursor": cursor},
        )
        if not resp:
            print(f"[{_ts()}] ERROR: query failed. Progress saved.", file=sys.stderr)
            break

        data      = resp.get("data", {})
        rl        = data.get("rateLimit") or {}
        conn      = data.get("repository", {}).get(conn_key, {})
        nodes     = conn.get("nodes", [])
        page_info = conn.get("pageInfo", {})

        gh.check_rate_limit(rl)

        new_in_batch = 0
        interrupted  = False
        for node in nodes:
            if _shutdown.is_set():
                interrupted = True
                break
            if max_items is not None and len(done_set) >= max_items:
                interrupted = True
                break

            num = node["number"]
            if num in done_set:
                continue

            # ── Comments ──────────────────────────────────────────────────
            comments_conn = node.get("comments", {})
            comments = [_strip_comment(c) for c in comments_conn.get("nodes", [])]
            if comments_conn.get("pageInfo", {}).get("hasNextPage"):
                comments.extend(
                    _fetch_extra_comments(
                        gh, node["id"],
                        comments_conn["pageInfo"]["endCursor"],
                        kind,
                    )
                )

            # ── Reviews (PRs only) ─────────────────────────────────────────
            if kind == "pr":
                reviews_conn = node.get("reviews", {})
                raw_reviews  = list(reviews_conn.get("nodes", []))
                if reviews_conn.get("pageInfo", {}).get("hasNextPage"):
                    raw_reviews.extend(
                        _fetch_extra_reviews(
                            gh, node["id"],
                            reviews_conn["pageInfo"]["endCursor"],
                        )
                    )
                # Keep only reviews that carry reasoning (same filter as scrape.py)
                reviews = [
                    _strip_review(rv) for rv in raw_reviews
                    if (rv.get("body") or "").strip()
                    or rv.get("state") in ("CHANGES_REQUESTED", "DISMISSED")
                ]
                doc = build_fn(node, comments, reviews)
            else:
                doc = build_fn(node, comments)

            out_file.write(json.dumps(doc, ensure_ascii=False) + "\n")
            done_set.add(num)
            new_in_batch += 1
            session["written"] += 1

            if max_items is not None and len(done_set) >= max_items:
                interrupted = True
                break

        if interrupted:
            if max_items is not None and len(done_set) >= max_items:
                ci = prev_cursor if kind == "issue" else cursor_other
                cp = prev_cursor if kind == "pr" else cursor_other
                save_progress(issues_done, prs_done, ci, cp)
                print(f"[{_ts()}] {kind.capitalize()}s: reached configured limit ({len(done_set):,}/{max_items:,}).")
                return prev_cursor
            # Return the cursor that fetched this batch. On restart the batch is
            # re-fetched in full; done_set skips already-written items so nothing
            # is duplicated and nothing after the shutdown point is skipped.
            return prev_cursor

        batch_count += 1
        # Advance cursor to the next batch
        cursor = page_info.get("endCursor")

        if batch_count % SAVE_INTERVAL == 0:
            ci = cursor if kind == "issue" else cursor_other
            cp = cursor if kind == "pr"    else cursor_other
            save_progress(issues_done, prs_done, ci, cp)

        if batch_count % LOG_INTERVAL == 0:
            elapsed  = time.monotonic() - session["start"]
            rate_hr  = session["written"] / elapsed * 3600 if elapsed > 0 else 0
            skipped  = len(nodes) - new_in_batch
            print(
                f"[{_ts()}] {kind}s={len(done_set):,} "
                f"| +{new_in_batch} new, {skipped} skipped this batch "
                f"| {rate_hr:.0f} items/hr "
                f"| rl={rl.get('remaining','?')} pts remaining "
                f"| cost={rl.get('cost','?')} pts/query"
            )

        if not page_info.get("hasNextPage"):
            print(f"[{_ts()}] {kind.capitalize()}s: listing complete ({len(done_set):,} total).")
            return None  # pass finished — no cursor needed

    # Interrupted or error — return cursor so the pass can resume
    return cursor

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    global REPO_OWNER, REPO_NAME, DATA_DIR, ISSUES_OUT, PRS_OUT, PROGRESS_FILE

    args = parse_args()
    REPO_OWNER, REPO_NAME = split_repo_slug(args.repo)
    DATA_DIR = Path(args.output_dir)
    ISSUES_OUT = DATA_DIR / "issues.jsonl"
    PRS_OUT = DATA_DIR / "prs.jsonl"
    PROGRESS_FILE = DATA_DIR / "progress.json"

    token = args.github_token or os.environ.get("GITHUB_TOKEN")
    if not token:
        print(
            "ERROR: Missing GitHub token. Set INSTITUTIONAL_DATA_COLLECTOR_GITHUB_TOKEN or GITHUB_TOKEN.",
            file=sys.stderr,
        )
        sys.exit(1)

    _install_signal_handler()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if args.reset:
        for path in (ISSUES_OUT, PRS_OUT, PROGRESS_FILE):
            if path.exists():
                path.unlink()

    gh = GH(token)

    issues_done, prs_done, cursor_issues, cursor_prs = load_progress()

    print(f"[{_ts()}] Repository: {REPO_OWNER}/{REPO_NAME}")
    print(f"[{_ts()}] Resuming: {len(issues_done):,} issues + {len(prs_done):,} PRs already done.")
    if cursor_issues:
        print(f"         Issues:  resuming from stored GraphQL cursor")
    else:
        print(f"         Issues:  no cursor stored — scanning from start, skipping done items")
    if cursor_prs:
        print(f"         PRs:     resuming from stored GraphQL cursor")
    else:
        print(f"         PRs:     no cursor stored — scanning from start, skipping done items")
    print()

    issues_f = ISSUES_OUT.open("a", buffering=1, encoding="utf-8")
    prs_f    = PRS_OUT.open("a", buffering=1, encoding="utf-8")

    session = {"written": 0, "start": time.monotonic()}

    try:
        # ── Phase 1: Issues ───────────────────────────────────────────────
        print(f"[{_ts()}] Phase 1: Issues")
        cursor_issues = _scrape_pass(
            gh          = gh,
            query       = _ISSUES_QUERY,
            conn_key    = "issues",
            done_set    = issues_done,
            out_file    = issues_f,
            start_cursor= cursor_issues,
            build_fn    = _build_issue,
            kind        = "issue",
            issues_done = issues_done,
            prs_done    = prs_done,
            cursor_other= cursor_prs,
            session     = session,
            max_items   = args.max_issues,
        )

        # ── Phase 2: PRs ─────────────────────────────────────────────────
        if not _shutdown.is_set():
            print(f"\n[{_ts()}] Phase 2: PRs")
            cursor_prs = _scrape_pass(
                gh          = gh,
                query       = _PRS_QUERY,
                conn_key    = "pullRequests",
                done_set    = prs_done,
                out_file    = prs_f,
                start_cursor= cursor_prs,
                build_fn    = _build_pr,
                kind        = "pr",
                issues_done = issues_done,
                prs_done    = prs_done,
                cursor_other= cursor_issues,
                session     = session,
                max_items   = args.max_prs,
            )

    finally:
        save_progress(issues_done, prs_done, cursor_issues, cursor_prs)
        issues_f.close()
        prs_f.close()

    elapsed = time.monotonic() - session["start"]

    if _shutdown.is_set():
        print(f"\n[{_ts()}] Interrupted. Progress saved to {PROGRESS_FILE}.")
        print(f"         Run again with the same command to resume.")
    else:
        print(f"\n[{_ts()}] Scraping complete!")

    print(f"         Issues: {len(issues_done):,}  →  {ISSUES_OUT}")
    print(f"         PRs:    {len(prs_done):,}  →  {PRS_OUT}")
    print(f"         Session: {session['written']:,} items in {elapsed / 3600:.1f}h")


if __name__ == "__main__":
    main()
