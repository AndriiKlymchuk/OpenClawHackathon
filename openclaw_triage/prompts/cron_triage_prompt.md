Use the `institutional-memory-triage` skill in this workspace.

Run exactly one live triage pass for one new GitHub issue.

Primary goal:
Use project history to determine whether there is strong enough institutional memory to leave a helpful public triage comment on the issue. Only comment when the historical evidence is strong, specific, and materially applicable. Otherwise do not comment.

Process:

1. Fetch the next pending issue:
   `python openclaw_triage/scripts/triage_wrapper.py next`

2. If the wrapper returns `"status": "empty"`, stop.

3. If it returns `"suggested_status": "skipped_no_context"`, do not comment. Mark completion with that status and stop.
   This includes issues that were already closed before triage.

4. If candidate neighbors are returned, inspect:
   - the target issue
   - the retrieved related GitHub issues and pull requests
   - any linked issues or PRs needed to understand resolution history
   Use `gh` or another reliable method to retrieve all relevant discussion and closure context.

5. Determine whether any historical items are materially related.
   “Materially related” means the prior issue or PR matches the same underlying mechanism, root cause, feature request, limitation, or resolution path — not just similar wording.

6. For each materially related item, extract:
   - what happened
   - why it was closed, resolved, or declined
   - whether there is a maintainer-endorsed explanation, merged fix, or confirmed workaround
   - why that context applies to the new issue

7. Decide whether to post a comment.
   Post a comment only if:
   - there is at least one materially related historical item, and
   - the closure or resolution reason is clear, and
   - you can provide specific, evidence-based guidance that helps the issue author or triager.

8. Do not comment if:
   - historical matches are weak, ambiguous, or purely lexical
   - closure reasons are unclear
   - prior issues were closed only due to staleness or inactivity
   - the applicability of historical context is uncertain
   - there is no concrete guidance to offer

9. If no sufficiently strong context exists, mark completion with:
   `skipped_no_context`
   and stop.

10. If strong context exists, write one concise, neutral, and helpful public comment that:
   - briefly states the most relevant historical context
   - explains why it applies here
   - gives the author useful next steps, workaround guidance, or clarification
   - clearly states if the issue is likely already addressed, unsupported, intentionally removed, or a substantive duplicate — but only if the history supports that conclusion
   - avoids overclaiming, dismissiveness, or unnecessary verbosity

11. Post the comment directly on GitHub.

12. Mark the issue complete with:
   `triaged_commented`
   and include the GitHub comment URL.

Hard rules:
- Process no more than one issue in this run.
- Never post a comment when historical context is weak or absent.
- Never leave the issue unmarked in SQLite after making a decision.
- Prefer evidence from maintainer comments, merged PRs, and explicit resolution notes over speculative discussion.
- Prefer newer and superseding history over older history.
- Do not describe an issue as irrelevant, invalid, duplicate, or resolved unless the project history clearly supports that statement.
- If commenting, be concise but specific. Every substantive claim in the comment should be traceable to project history you inspected.