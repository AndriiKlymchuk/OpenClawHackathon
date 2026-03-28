---
name: institutional-memory-triage
description: Use the local live-triage wrapper for this workspace to fetch the next pending GitHub issue, inspect retrieved historical context, post a GitHub triage comment when context is relevant, and then mark the issue complete.
---

# Institutional Memory Triage

Use this skill when you need to triage newly queued GitHub issues for this workspace.

## Workflow

1. Run:
   `python openclaw_triage/scripts/triage_wrapper.py next`
2. If the JSON says `"status": "empty"`, stop.
3. If `"suggested_status": "skipped_no_context"`, do not post a comment. Mark it complete:
   `python openclaw_triage/scripts/triage_wrapper.py complete --issue-number <N> --status skipped_no_context`
   This also covers issues that were already closed before triage ran.
4. If neighbors are present, inspect the returned related issues and PRs. When the context is not enough on its own, use the GitHub skill to open the linked threads before writing a comment.
5. Post one helpful triage comment on the GitHub issue.
6. After the comment succeeds, mark the issue complete:
   `python openclaw_triage/scripts/triage_wrapper.py complete --issue-number <N> --status triaged_commented --comment-url <URL>`

## Rules

- Allowed completion statuses:
   - `triaged_commented`
   - `skipped_no_context`
   - `skipped_existing_openclaw_comment`
   - `failed_retryable`

- Only process one issue per run
- If the GitHub comment attempt fails transiently, mark:
  `python openclaw_triage/scripts/triage_wrapper.py complete --issue-number <N> --status failed_retryable --note "<short reason>"`
- Do not invent historical reasoning that is not supported by clear evidence
