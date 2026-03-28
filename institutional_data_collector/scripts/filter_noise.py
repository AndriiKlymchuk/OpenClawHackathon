#!/usr/bin/env python3
"""
filter_noise.py — Strip bot noise from scraped JSONL data

Reads collector `01_scraped` JSONL and writes collector `02_filtered` JSONL.
Prints a per-bot breakdown of what was removed.

Bot classification (derived from sampling 2,000 items per file):

  STRIP_ALL — remove every comment by this author, regardless of content:
    openclaw-barnacle[bot]       Stale automation: "marked as stale/closed due to inactivity"
    vercel[bot]                  Deploy authorization requests, no signal
    dependabot[bot]              Package management noise
    chatgpt-codex-connector[bot] Templated "Codex Review" boilerplate, uniform structure
    chatgpt-codex-connector      Same bot, login without [bot] suffix (4,954 comments)
    paragon-review[bot]          "Paragon Review Unavailable" service error messages
    github-actions[bot]          All 136 comments are identical "formal models drift" template
    blacksmith-sh[bot]           5 comments, no institutional value
    github-advanced-security[bot] 3 comments, no institutional value

  STRIP_IF_TEMPLATE — remove only comments that match a known template pattern:
    clawdinator[bot]             Keep technical triage (FD leak analysis, etc.)
                                 Strip Terminator-themed PR closure messages
    greptile-apps[bot]           Keep: code reviews (<details>/<details open>), PR summaries
                                       (<h3>Greptile Summary</h3>), and follow-up prose
                                 Strip: footer stubs (<sub>N files reviewed</sub>),
                                        status messages (<!-- greptile-status -->),
                                        no-issues notifications

  KEEP_ALL — never strip, regardless of author type:
    copilot-pull-request-reviewer[bot]  PR summaries describing why a PR exists / what it does
    cursor[bot]                         PR summaries with risk assessment
    aisle-research-bot[bot]             Security vulnerability findings (CWE, file location)
    All human authors                   No [bot] suffix = human

Content-based filters — applied to all authors not in KEEP_ALL:
  Bot invocation triggers   Bare @codex review, @greptileai, /review, etc. — zero content
  Triage/closure templates  Repeated procedural messages: "Closing this PR because it looks
                            dirty", "Landed via temp rebase onto main.", etc.
                            NOTE: "Merged via squash." is intentionally NOT filtered —
                            every such comment contains a human-written change summary.
  Reaction-only comments    Pure social signals: "+1", "same", "me too", "thanks", etc.

Item-level filters (applied only to items with no surviving discussion):
  Garbage items             Fewer than 5 meaningful chars in title+body, or title matches
                            explicit garbage patterns (null, test, mistake, deleted, etc.)

Usage:
    python institutional_data_collector/scripts/filter_noise.py [--dry-run]

Options:
    --dry-run    Print stats without writing output files
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from collector_common import FILTERED_DIR, SCRAPED_DIR

# ── Configuration ─────────────────────────────────────────────────────────────

DATA_IN = SCRAPED_DIR
DATA_OUT = FILTERED_DIR
ISSUES_IN = DATA_IN / "issues.jsonl"
PRS_IN = DATA_IN / "prs.jsonl"
# Items with surviving human discussion → LLM compaction
ISSUES_OUT = DATA_OUT / "issues.jsonl"
PRS_OUT    = DATA_OUT / "prs.jsonl"
# Items with no surviving discussion → direct embedding (title+body only)
ISSUES_NO_DISC_OUT = DATA_OUT / "issues_no_discussion.jsonl"
PRS_NO_DISC_OUT    = DATA_OUT / "prs_no_discussion.jsonl"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Filter institutional collector JSONL noise.")
    parser.add_argument("--input-dir", default=str(DATA_IN))
    parser.add_argument("--output-dir", default=str(DATA_OUT))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--progress-every", type=int, default=1000)
    return parser.parse_args()

# Authors whose every comment is stripped unconditionally
STRIP_ALL: frozenset[str] = frozenset({
    "openclaw-barnacle[bot]",        # stale/close automation
    "vercel[bot]",                   # deploy auth noise
    "dependabot[bot]",               # package management
    "chatgpt-codex-connector[bot]",  # templated Codex Review boilerplate
    "chatgpt-codex-connector",       # same bot, login without [bot] suffix
    "paragon-review[bot]",           # service unavailable messages
    "github-actions[bot]",           # all 136 comments identical "formal models drift" template
    "blacksmith-sh[bot]",            # 5 comments, no institutional value
    "github-advanced-security[bot]", # 3 comments, no institutional value
})

# Authors with known Bots that produce MIXED content:
# keep the substantive ones, strip the templated ones
STRIP_IF_TEMPLATE: frozenset[str] = frozenset({
    "clawdinator[bot]",
    "greptile-apps[bot]",
})

# Authors we explicitly preserve regardless of [bot] suffix
KEEP_ALL: frozenset[str] = frozenset({
    "copilot-pull-request-reviewer[bot]",  # PR overview summaries
    "cursor[bot]",                          # PR summaries + risk assessment
    "aisle-research-bot[bot]",              # security findings
})

# ── Template detection ────────────────────────────────────────────────────────

# clawdinator's Terminator-themed closure messages always start with this header.
# The two technical triage comments in the dataset don't contain it.
_CLAWDINATOR_TEMPLATE = "CLAWDINATOR FIELD REPORT"

def _is_template(author: str, body: str) -> bool:
    """Return True if this STRIP_IF_TEMPLATE comment should be stripped."""
    if author == "clawdinator[bot]":
        return _CLAWDINATOR_TEMPLATE in body
    if author == "greptile-apps[bot]":
        # Greptile produces several distinct comment formats:
        #   KEEP — substantive content:
        #     <details>      — inline code review with file/line citations
        #     <details open> — same, expanded by default
        #     <h3>Greptile Summary</h3> — full PR description summary
        #     Follow-up prose — "Excellent work! The fix looks solid..." etc.
        #   STRIP — known templates with no institutional knowledge:
        #     <sub>N files reviewed…</sub>  — footer-only review stub
        #     <!-- greptile-status -->       — "too many files" status message
        #     <h3>Greptile found no issues!</h3> — no-op notification
        stripped = body.strip()
        return (
            stripped.startswith("<sub>")
            or stripped.startswith("<!-- greptile-status -->")
            or stripped.startswith("<h3>Greptile found no issues!")
        )
    return False  # unknown STRIP_IF_TEMPLATE author — keep it safe, preserve


# ── Content-based filters (apply to all non-KEEP_ALL authors) ─────────────────

# Bot invocation triggers: the entire comment body is a bare tool-trigger command.
# Only matches when the stripped body is EXACTLY the trigger — nothing else.
_BOT_INVOCATION_RE = re.compile(
    r"^(?:"
    r"@codex(?:\s+(?:please\s+)?review)?"
    r"|@greptileai(?:\s+(?:please\s+)?review)?"
    r"|@greptile(?:\s+(?:please\s+)?review)?"
    r"|@greptile-apps(?:\s+(?:please\s+)?review)?"
    r"|/review"
    r")$",
    re.IGNORECASE,
)

# Triage and closure template prefixes — procedural messages copy-pasted across
# hundreds of items, carrying no institutional knowledge.
_TRIAGE_TEMPLATE_PREFIXES: tuple[str, ...] = (
    "Closing this PR because it looks dirty",
    "Closing this PR because author has > 10 active PRs",
    "Closing to manage active PR count.",
    "OpenClaw Maintainer Triage // Issue Closure",
    "Hello from the triage desert",
    "Closing as AI-assisted stale-fix triage",
    "Closing this issue due to inactivity",
    "Landed via temp rebase onto main.",
    # NOTE: "Merged via squash." is intentionally excluded. Every such comment
    # contains a human-written change summary after the prefix (squash commit hash,
    # "Changes: ...", test results). That content is institutional knowledge.
)

# Reaction-only bodies: pure social signals with zero informational content.
# Kept deliberately narrow — only unambiguous single-reaction strings.
_REACTION_BODIES: frozenset[str] = frozenset({
    "+1", "+1.",
    "same", "same.", "same here", "same here.",
    "same issue", "same issue.", "same error", "same error.",
    "me too", "me too.",
    "thank you!", "thank you", "thanks!", "thanks",
    "lgtm", "lgtm!",
    "👍", "🙏",
    "i'd like to work on this!", "i'd like to work on this! 🙋",
})


def _is_bot_invocation(body: str) -> bool:
    """Return True if the entire comment is a bare bot trigger command."""
    return bool(_BOT_INVOCATION_RE.match(body.strip()))


def _is_triage_template(body: str) -> bool:
    """Return True if the comment starts with a known triage/closure template."""
    stripped = body.strip()
    return any(stripped.startswith(prefix) for prefix in _TRIAGE_TEMPLATE_PREFIXES)


def _is_reaction_only(body: str) -> bool:
    """Return True if the comment is a pure social reaction with no informational content."""
    return body.strip().lower() in _REACTION_BODIES


# Explicit garbage title patterns — only matched when an item has no surviving
# discussion.  Items with discussion are always kept regardless of title quality.
_GARBAGE_TITLE_RE = re.compile(
    r"^(?:"
    r"null|na|n/a|none|nil"                              # null placeholders
    r"|error|bug|issue|pr"                              # generic non-titles
    r"|new\s+issue\s+title"                              # GitHub issue template default
    r"|hello+|hey+|hi\b"                                 # greetings
    r"|test(?:\s+\w+){0,3}"                              # test, test debug, test body…
    r"|mistake[sd]?"                                     # mistake, mistakes
    r"|(?:this\s+(?:was\s+)?a\s+)?(?:test|mistake)"
    r"|(?:created?|filed?|submitted?|opened?)"
      r"\s+(?:in\s+)?(?:by\s+)?(?:error|mistake|accident)"
    r"|opened?\s+by\s+mistake"
    r"|please\s+delete"
    r"|\[?(?:deleted?|removed?|redacted?|withdrawn?|accident)\]?"
    r"|\((?:removed?|withdrawn?)\)"
    r"|closed?\b|superseded\s+issue"
    r"|wrong\s+(?:issue|repo|project)"
    r"|pull\s+request"                                   # literally titled "pull request"
    r"|erroneous\s+\w+"
    r")$",
    re.IGNORECASE,
)

_AUTOMATION_ONLY_BODY_PREFIXES: tuple[str, ...] = (
    "<!-- greptile_comment -->",
    "<h2>Greptile Overview</h2>",
    "<h3>Greptile Summary</h3>",
)


def _is_garbage_item(item: dict) -> bool:
    """Return True if a no-discussion item has no useful content to embed.

    Only call this for items where no comments survived filtering — items with
    surviving discussion are always kept regardless of title quality.
    """
    title = (item.get("title") or "").strip()
    body = (item.get("body") or "").strip()
    title_words = [w for w in re.split(r"\s+", title) if w]
    body_is_automation_only = any(body.startswith(prefix) for prefix in _AUTOMATION_ONLY_BODY_PREFIXES)
    # Count alphanumeric chars only (works for CJK too via \w with Unicode)
    meaningful = re.sub(r"[^\w]", "", title + body, flags=re.UNICODE)
    if len(meaningful) < 5:
        return True
    if re.match(r"^pr[/\s_-]?\d+$", title, re.IGNORECASE):
        return True
    if len(title_words) <= 2 and len(title) < 16 and (not body or body_is_automation_only):
        return True
    return bool(_GARBAGE_TITLE_RE.match(title))


# ── Core filtering logic ──────────────────────────────────────────────────────

def _keep_comment(author: str | None, body: str) -> tuple[bool, str]:
    """Return (keep, stats_key) for a comment.

    stats_key is used as the by_author dict key in Stats — either the author
    name (for author-based decisions) or a synthetic key like "<bot-invocation>"
    (for content-based decisions).  The stats_key is only meaningful when
    keep=False.
    """
    author_key = author or "<none>"

    # KEEP_ALL bypasses all content filters — these bots are always valuable.
    if author in KEEP_ALL:
        return True, author_key

    # Content-based filters applied before author-based logic so they catch
    # both human and unknown-bot authors.
    if _is_bot_invocation(body):
        return False, "<bot-invocation>"
    if _is_triage_template(body):
        return False, "<triage-template>"
    if _is_reaction_only(body):
        return False, "<reaction-only>"

    if author is None:
        return True, author_key  # ghost/deleted user — keep, body may have content

    if author in STRIP_ALL:
        return False, author_key

    if author in STRIP_IF_TEMPLATE:
        return (not _is_template(author, body)), author_key

    # Not in any explicit list.
    # Human authors never have '[bot]' in their GitHub login.
    # Unknown bots we haven't seen: preserve by default.
    return True, author_key


def filter_item(item: dict) -> tuple[dict, dict]:
    """
    Filter one issue or PR dict.
    Returns (filtered_item, stats_dict).
    stats_dict maps author -> {"kept": n, "stripped": n, "stripped_bytes": n}
    """
    stats: dict[str, dict] = defaultdict(lambda: {"kept": 0, "stripped": 0, "stripped_bytes": 0})

    def process_comments(comments: list[dict]) -> list[dict]:
        kept = []
        for c in comments:
            author = c.get("author") or None
            body = c.get("body") or ""
            keep, key = _keep_comment(author, body)
            if keep:
                kept.append(c)
                stats[author or "<none>"]["kept"] += 1
            else:
                stats[key]["stripped"] += 1
                stats[key]["stripped_bytes"] += len(body.encode("utf-8"))
        return kept

    filtered = dict(item)
    filtered["comments"] = process_comments(item.get("comments") or [])

    if item.get("type") == "pr":
        filtered["reviews"] = process_comments(item.get("reviews") or [])

    return filtered, dict(stats)


# ── Stats accumulator ─────────────────────────────────────────────────────────

class Stats:
    def __init__(self):
        self.items_in = 0
        self.items_out = 0
        self.items_garbage_skipped = 0
        self.items_with_discussion = 0     # → LLM compaction
        self.items_no_discussion = 0       # → direct embedding
        # per-author (or synthetic content-filter key): kept, stripped, stripped_bytes
        self.by_author: dict[str, dict] = defaultdict(
            lambda: {"kept": 0, "stripped": 0, "stripped_bytes": 0}
        )

    def merge(self, item_stats: dict):
        for author, counts in item_stats.items():
            self.by_author[author]["kept"]          += counts["kept"]
            self.by_author[author]["stripped"]      += counts["stripped"]
            self.by_author[author]["stripped_bytes"] += counts["stripped_bytes"]

    def total_stripped(self) -> int:
        return sum(v["stripped"] for v in self.by_author.values())

    def total_kept(self) -> int:
        return sum(v["kept"] for v in self.by_author.values())

    def total_stripped_bytes(self) -> int:
        return sum(v["stripped_bytes"] for v in self.by_author.values())

    def print_report(self, label: str):
        stripped = self.total_stripped()
        kept = self.total_kept()
        total = stripped + kept
        saved_bytes = self.total_stripped_bytes()
        pct = 100 * stripped / total if total else 0

        print(f"\n{'─' * 60}")
        print(f"  {label}")
        print(f"{'─' * 60}")
        print(f"  Items:    {self.items_in:>7,} in  →  {self.items_out:>7,} out"
              + (f"  ({self.items_garbage_skipped:,} garbage skipped)" if self.items_garbage_skipped else ""))
        print(f"            {self.items_with_discussion:>7,} with discussion  (→ LLM compaction)")
        print(f"            {self.items_no_discussion:>7,} no discussion     (→ direct embedding)")
        print(f"  Comments: {total:>7,} total  →  {kept:>7,} kept, {stripped:>7,} stripped ({pct:.1f}%)")
        print(f"  Bytes saved: {saved_bytes:>10,}  (~{saved_bytes / 1024 / 1024:.1f} MB)")

        # Show only authors/keys that had something stripped.
        # Synthetic content-filter keys (angle-bracket names) are shown first.
        stripped_entries = {
            a: v for a, v in self.by_author.items() if v["stripped"] > 0
        }
        if stripped_entries:
            print(f"\n  Stripped by author / filter:")
            print(f"  {'Author / filter':<42} {'Stripped':>8} {'Bytes':>10}")
            print(f"  {'-'*42} {'-'*8} {'-'*10}")
            # synthetic content-filter keys first, then author keys by bytes desc
            def sort_key(item):
                name, v = item
                is_synthetic = name.startswith("<")
                return (0 if is_synthetic else 1, -v["stripped_bytes"])
            for name, v in sorted(stripped_entries.items(), key=sort_key):
                print(f"  {name:<42} {v['stripped']:>8,} {v['stripped_bytes']:>10,}")


# ── Processing ────────────────────────────────────────────────────────────────

def process_file(
    in_path: Path,
    out_path: Path,
    no_disc_path: Path,
    dry_run: bool,
    progress_every: int,
) -> Stats:
    stats = Stats()

    if not in_path.exists():
        print(f"[warn] {in_path} not found — skipping", file=sys.stderr)
        return stats

    out_f         = None if dry_run else out_path.open("w", encoding="utf-8", buffering=1)
    no_disc_f     = None if dry_run else no_disc_path.open("w", encoding="utf-8", buffering=1)

    try:
        with in_path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                item = json.loads(line)
                stats.items_in += 1

                filtered, item_stats = filter_item(item)
                stats.merge(item_stats)

                has_discussion = bool(
                    filtered.get("comments") or filtered.get("reviews")
                )
                if has_discussion:
                    # Always keep items with surviving discussion, even if
                    # the title is short — the thread carries the knowledge.
                    stats.items_with_discussion += 1
                    stats.items_out += 1
                    if out_f is not None:
                        out_f.write(json.dumps(filtered, ensure_ascii=False) + "\n")
                elif _is_garbage_item(item):
                    # No discussion and no useful content — nothing to embed.
                    stats.items_garbage_skipped += 1
                else:
                    stats.items_no_discussion += 1
                    stats.items_out += 1
                    if no_disc_f is not None:
                        no_disc_f.write(json.dumps(filtered, ensure_ascii=False) + "\n")
                if progress_every > 0 and stats.items_in % progress_every == 0:
                    print(f"  processed {stats.items_in:,} items from {in_path.name}")
    finally:
        if out_f is not None:
            out_f.close()
        if no_disc_f is not None:
            no_disc_f.close()

    return stats


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    args = parse_args()
    dry_run = args.dry_run
    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)

    issues_in = input_dir / "issues.jsonl"
    prs_in = input_dir / "prs.jsonl"
    issues_out = output_dir / "issues.jsonl"
    prs_out = output_dir / "prs.jsonl"
    issues_no_disc_out = output_dir / "issues_no_discussion.jsonl"
    prs_no_disc_out = output_dir / "prs_no_discussion.jsonl"

    if dry_run:
        print("DRY RUN — no files will be written\n")
    else:
        output_dir.mkdir(parents=True, exist_ok=True)
        print(f"Output (discussion):    {issues_out}, {prs_out}")
        print(f"Output (no discussion): {issues_no_disc_out}, {prs_no_disc_out}\n")

    print(f"Processing {issues_in} ...")
    issues_stats = process_file(issues_in, issues_out, issues_no_disc_out, dry_run, args.progress_every)
    issues_stats.print_report("issues.jsonl")

    print(f"\nProcessing {prs_in} ...")
    prs_stats = process_file(prs_in, prs_out, prs_no_disc_out, dry_run, args.progress_every)
    prs_stats.print_report("prs.jsonl")

    # Combined summary
    total_in = issues_stats.items_in + prs_stats.items_in
    total_garbage = issues_stats.items_garbage_skipped + prs_stats.items_garbage_skipped
    total_out = issues_stats.items_out + prs_stats.items_out
    total_stripped = issues_stats.total_stripped() + prs_stats.total_stripped()
    total_kept = issues_stats.total_kept() + prs_stats.total_kept()
    total_saved = issues_stats.total_stripped_bytes() + prs_stats.total_stripped_bytes()
    total = total_stripped + total_kept
    pct = 100 * total_stripped / total if total else 0

    total_with_disc = issues_stats.items_with_discussion + prs_stats.items_with_discussion
    total_no_disc   = issues_stats.items_no_discussion   + prs_stats.items_no_discussion

    print(f"\n{'═' * 60}")
    print(f"  TOTAL across {total_in:,} items")
    print(f"{'═' * 60}")
    print(f"  Items out:         {total_out:,} / {total_in:,} ({total_garbage:,} garbage skipped)")
    print(f"    with discussion: {total_with_disc:,}  (→ LLM compaction)")
    print(f"    no discussion:   {total_no_disc:,}  (→ direct embedding)")
    print(f"  Comments stripped: {total_stripped:,} / {total:,} ({pct:.1f}%)")
    print(f"  Bytes saved:       {total_saved:,} ({total_saved / 1024 / 1024:.1f} MB)")
    if not dry_run:
        print(f"\n  Written:")
        print(f"    {issues_out}  ({issues_stats.items_with_discussion:,} items)")
        print(f"    {prs_out}  ({prs_stats.items_with_discussion:,} items)")
        print(f"    {issues_no_disc_out}  ({issues_stats.items_no_discussion:,} items)")
        print(f"    {prs_no_disc_out}  ({prs_stats.items_no_discussion:,} items)")


if __name__ == "__main__":
    main()
