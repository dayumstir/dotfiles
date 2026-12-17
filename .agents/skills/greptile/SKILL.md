---
name: greptile
description: Review a GitHub pull request in Greptile's format and post it on the PR as a summary comment plus inline findings.
disable-model-invocation: true
---

# Greptile-style PR review

Review one pull request for defects that can be proven from the code, decide whether it is safe to merge, and post the review on the PR. The format and standards mirror Greptile's own PR reviews: short, concrete, and quiet when there is nothing to say.

The job has three parts: gather context, review, then hand a small JSON file to `scripts/post_review.py`, which renders the markdown and posts it. Write the judgement; let the script handle layout, links, and the GitHub API.

## 1. Gather context

Resolve the PR: use the number the user gave, otherwise the PR for the current branch (`gh pr view --json number`). If there is no PR, say so and stop - this skill posts to a PR, so it has nothing to do without one.

Collect, in parallel where possible:

- `gh pr view <n> --json number,title,body,author,baseRefName,headRefName,headRefOid,comments,reviews`
- `gh pr diff <n>`
- The linked issue, when the title, branch, or description names one. The repo's agent instructions usually say where issues live (GitHub, Linear, Jira). The issue says what the change is meant to do, which is how you tell a bug from an intended decision.
- Earlier rounds of this review: the PR comment containing `<!-- local_greptile_summary`, inline comments containing `<!-- local_greptile_finding -->`, and any replies under them (`gh api repos/{owner}/{repo}/pulls/<n>/comments`).

Read the code at the PR head, not whatever happens to be checked out. If `git rev-parse HEAD` differs from `headRefOid`, run `git fetch origin pull/<n>/head` and read with `git show <sha>:<path>` and `git grep <pattern> <sha>`. Do not switch the user's branch.

A diff alone hides most real bugs. For each changed function, read its callers, the other writers of the same rows or cache keys, and the tests. The findings worth posting usually come from how the change meets code the diff does not show.

## 2. Review

### What counts as a finding

A finding is a concrete failure introduced or exposed by this PR. You must be able to name the trigger, the code path, and what the user or the system observes. If you cannot, it is not a finding yet - either read more code until you can, or drop it.

Look hardest where reviews like this most often find real bugs:

- concurrent requests: check-then-write races, lock order, authorization checked before a transaction but not inside it
- stale client state: caches not invalidated, in-flight responses applied after the input changed, pending flags never reset
- failure paths: rejected promises, failed queries that leave a screen stuck on loading, partial writes
- deploy and migration order: code that reads a column or table the deploy does not create
- limits and numeric edges: caps the UI lets the user exceed, rounding, integer range
- accessibility and narrow viewports
- new risky behaviour with no test that would catch its regression

Leave out style, naming, formatting, and "consider" suggestions with no failure behind them. A review that posts nothing is the common, correct result: most PRs have no findings. Padding a clean PR with weak findings teaches the author to ignore the comments.

If the PR description, the issue, or a reply says a behaviour is intentional, do not report it. Mention it in `notes` as an acknowledgment so the author can see you read it.

### Priority

- `P1`: breaks a user flow, loses or corrupts data, or should block the merge.
- `P2`: real but non-blocking - an edge case, missing coverage, degraded UX.

Set `security: true` when the finding affects authorization, privacy, or data exposure, and fill `verified` with one sentence on how you confirmed it. Security claims get that extra sentence because a wrong one costs the author the most time.

### Writing a finding

- `title`: 3 to 5 words, sentence case, naming the consequence rather than the fix. "Balances fails during a save", not "Use a single query".
- `body`: 2 to 5 sentences. Open with the trigger ("If...", "When...") or the function at fault. Put identifiers in backticks, give concrete values where they make the case obvious (`0.49999999999` and `0.50000000001` both become `0.5`), and end on what the user sees.
- `fix`: one or two imperative sentences. Say what to change, not how to type it.
- `path`, `line`, optional `start_line`: the lines responsible, on the new side of the diff. Lines outside the diff cannot take an inline comment; the script then lists the finding in the summary only and warns you, so prefer the changed lines that cause the problem.

### Overall judgement

- `confidence` (1 to 5) that the PR is safe to merge. 5: nothing actionable. 4: safe with a non-blocking issue, or one fix needed first. 3 and below: several blocking problems; rare.
- `impact` (`Low`, `Medium`, `High`, `Critical`): how much of the product the change touches, independent of what you found. A copy tweak is Low; most feature work is Medium; money, auth, data storage, and infrastructure are High; Critical is for session or security plumbing.
- `impact_reason`: one sentence on what the change affects. Only when there are findings.
- `verdict`: one sentence. "The PR appears safe to merge; no actionable issues were found." or name what must be fixed first and why: "Fix the ledger's mixed reads before merging so concurrent expense saves cannot break balance pages."
- `summary`: one sentence on what the PR does.
- `bullets`: 1 to 5, at most 12 words each, written as outcomes a user of the app would notice, with no code identifiers. "Member rows expand to show who owes whom."
- `diagram`: optional Mermaid source (`flowchart` or `sequenceDiagram`). Include one only when a flow, race, or data path is easier to see than to read - roughly one review in three. A race between two actors is the classic case for a sequence diagram.
- `notes`: optional. State what you could not verify ("Tests were inspected, not run."), acknowledgments of the author's stated plans, and on a re-review what changed since last time.

### Re-reviews

If an earlier round exists, review only what changed since its last reviewed commit, and read the replies under earlier findings.

- Say in `verdict` or `notes` which earlier findings are fixed.
- Do not post a fixed or withdrawn finding again. If the author's reply shows a finding was wrong or intentional, drop it and say so in `notes`.
- For a finding that is still open, list it again with `existing_url` set to its inline comment's URL, so the summary links to the original thread instead of posting a duplicate.
- If nothing changed since the last round, say so plainly.

### Tone

Plain, direct English in short sentences. No praise, no hedging, no filler. The comment is posted in the user's name, so follow their own writing rules from their instructions.

## 3. Post

Write the review to a JSON file in the scratchpad (not in the repo), then run the script from inside the repo, since it uses `gh` to find the repository:

```bash
python3 ~/.claude/skills/greptile/scripts/post_review.py <review.json> --pr <n> --dry-run
```

`--dry-run` validates the file, checks each finding's lines against the diff, and prints exactly what would be posted without touching GitHub. Fix anything it reports, then run it again without `--dry-run` to post. Asking for this skill is the user's go-ahead to post; if they asked for a dry run or a preview, stop after `--dry-run` and show them the output instead.

Posting does two things: it submits one PR review holding the inline comments for new findings, then creates the summary comment, or updates it in place on a re-review so the PR keeps a single summary.

The comment goes out under the user's own GitHub account and its footer says it came from this local skill. Keep it that way - it is not a message from Greptile the company and should not look like one.

### review.json

```json
{
  "confidence": 4,
  "impact": "High",
  "impact_reason": "Expense changes affect balances and other shared group workflows.",
  "verdict": "Fix the ledger's mixed reads before merging so concurrent expense saves cannot break balance pages.",
  "summary": "Adds several payers per expense and calculates debts from each payer's contribution.",
  "bullets": [
    "Expenses can show who paid and how much each person covered.",
    "Balances divide each expense among its payers by what they paid."
  ],
  "findings": [
    {
      "priority": "P1",
      "security": false,
      "title": "Balances fails during a save",
      "path": "src/db/load-ledger.ts",
      "start_line": 58,
      "line": 59,
      "body": "`loadExpenseEntries` now reads splits and payers in separate queries without a shared snapshot. If an expense edit commits between those reads, it can combine old split amounts with new payer amounts. `payerDebts` then throws because the totals differ, so Balances or the group list fails to load.",
      "fix": "Read both sets in one query or use a shared, stable snapshot."
    }
  ],
  "diagram": "sequenceDiagram\n  participant Reader as Balances page\n  participant DB as Database\n  Reader->>DB: Read splits\n  Reader->>DB: Read payers",
  "notes": "Tests were inspected, not run."
}
```

`findings` may be empty, and `impact_reason`, `diagram`, `notes`, `start_line`, `security`, `verified`, and `existing_url` are optional. A review with no findings looks like this:

```json
{
  "confidence": 5,
  "impact": "Medium",
  "verdict": "The PR appears safe to merge; no actionable issues were found.",
  "summary": "Adds URL-backed Category and Payer filters for Expenses.",
  "bullets": ["Expense lists now filter by category and payer as well as search."],
  "findings": []
}
```

## 4. Report back

Tell the user the confidence score, the verdict, each finding's title with its priority, and the link to the summary comment that the script prints. If the script warned that a finding could not be placed inline, say which one.
