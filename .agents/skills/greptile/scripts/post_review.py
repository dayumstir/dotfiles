#!/usr/bin/env python3
"""Render a review.json as a Greptile-style PR review and post it with gh.

Usage: post_review.py <review.json> [--pr N] [--dry-run]
"""

import argparse
import json
import re
import subprocess
import sys

SUMMARY_MARKER = "<!-- local_greptile_summary"
FINDING_MARKER = "<!-- local_greptile_finding -->"
IMPACTS = ("Low", "Medium", "High", "Critical")
PRIORITIES = ("P1", "P2")
FIX_FOOTER = (
    "For each issue above, determine whether it is valid and should be fixed. "
    "If so, fix it directly."
)


def gh(*args, body=None):
    cmd = ["gh", *args]
    if body is not None:
        cmd += ["--input", "-"]
    result = subprocess.run(
        cmd,
        input=json.dumps(body) if body is not None else None,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.exit(f"gh {' '.join(args)} failed:\n{result.stderr.strip()}")
    return result.stdout


def gh_json(*args, body=None):
    out = gh(*args, body=body)
    return json.loads(out) if out.strip() else None


def gh_pages(path):
    pages = gh_json("api", "--paginate", "--slurp", path)
    return [item for page in pages for item in page]


def validate(review):
    errors = []

    def text(obj, key, where, required=True):
        value = obj.get(key)
        if value is None and not required:
            return
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{where}{key} must be a non-empty string")

    if review.get("confidence") not in (1, 2, 3, 4, 5):
        errors.append("confidence must be an integer from 1 to 5")
    if review.get("impact") not in IMPACTS:
        errors.append(f"impact must be one of {', '.join(IMPACTS)}")
    text(review, "verdict", "")
    text(review, "summary", "")
    for key in ("impact_reason", "diagram", "notes"):
        text(review, key, "", required=False)

    bullets = review.get("bullets")
    if not isinstance(bullets, list) or not 1 <= len(bullets) <= 5:
        errors.append("bullets must be a list of 1 to 5 strings")
    else:
        for bullet in bullets:
            if not isinstance(bullet, str) or not bullet.strip():
                errors.append("each bullet must be a non-empty string")
            elif len(bullet.split()) > 12:
                errors.append(f"bullet is over 12 words: {bullet!r}")

    findings = review.get("findings")
    if not isinstance(findings, list):
        errors.append("findings must be a list (it may be empty)")
        findings = []
    for i, finding in enumerate(findings, 1):
        where = f"findings[{i}]."
        if finding.get("priority") not in PRIORITIES:
            errors.append(f"{where}priority must be P1 or P2")
        for key in ("title", "path", "body", "fix"):
            text(finding, key, where)
        text(finding, "verified", where, required=False)
        text(finding, "existing_url", where, required=False)
        title = finding.get("title")
        if isinstance(title, str) and not 3 <= len(title.split()) <= 5:
            errors.append(f"{where}title must be 3 to 5 words: {title!r}")
        line, start = finding.get("line"), finding.get("start_line")
        if not isinstance(line, int) or line < 1:
            errors.append(f"{where}line must be a positive integer")
        elif start is not None and (not isinstance(start, int) or not 1 <= start <= line):
            errors.append(f"{where}start_line must be an integer from 1 to line")
        if finding.get("security") and not finding.get("verified"):
            errors.append(f"{where}verified is required when security is true")

    if errors:
        sys.exit("review.json is not valid:\n- " + "\n- ".join(errors))


def commentable_lines(patch):
    """Map each new-side line in a patch to the index of the hunk holding it."""
    lines = {}
    hunk = -1
    new_line = 0
    for row in (patch or "").split("\n"):
        header = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", row)
        if header:
            hunk += 1
            new_line = int(header.group(1))
        elif hunk >= 0 and row[:1] in ("+", " "):
            lines[new_line] = hunk
            new_line += 1
    return lines


def place(finding, files):
    """Return (anchor, None) for an inline comment, or (None, reason)."""
    path = finding["path"]
    if path not in files:
        return None, f"{path} is not changed in this PR"
    lines = files[path]
    line = finding["line"]
    if line not in lines:
        return None, f"{path}:{line} is outside the diff"
    anchor = {"path": path, "line": line, "side": "RIGHT"}
    start = finding.get("start_line")
    if start and start != line and lines.get(start) == lines[line]:
        anchor.update(start_line=start, start_side="RIGHT")
    return anchor, None


def location(finding):
    start, line = finding.get("start_line"), finding["line"]
    span = f"{start}-{line}" if start and start != line else str(line)
    return f"{finding['path']}:{span}"


def label(finding):
    tags = f"`{finding['priority']}`"
    if finding.get("security"):
        tags += " `Security`"
    return f"{tags} **{finding['title']}**"


def prose(finding):
    parts = [finding["body"].strip(), finding["fix"].strip()]
    if finding.get("verified"):
        parts.append(f"**How this was verified:** {finding['verified'].strip()}")
    return "\n\n".join(parts)


def fix_prompt(findings):
    issues = []
    for i, finding in enumerate(findings, 1):
        issues.append(
            f"### Issue {i}\n{location(finding)}\n"
            f"{finding['body'].strip()}\n\n{finding['fix'].strip()}"
        )
    prompt = "\n\n".join(issues) + f"\n\n---\n\n{FIX_FOOTER}"
    return (
        "<details><summary>Fix with agent prompt</summary>\n\n"
        f"`````markdown\n{prompt}\n`````\n\n</details>"
    )


def inline_body(finding):
    return "\n\n".join(
        [f"{label(finding)}\n\n{prose(finding)}", fix_prompt([finding]), FINDING_MARKER]
    )


def summary_body(review, urls, rounds, commit):
    findings = review["findings"]
    parts = [
        f"{SUMMARY_MARKER} reviews:{rounds} -->",
        f"## Confidence Score: {review['confidence']}/5",
    ]
    tag = f"**[{review['impact']} impact]**"
    if review.get("impact_reason"):
        parts += [f"{tag} {review['impact_reason'].strip()}", review["verdict"].strip()]
    else:
        parts.append(f"{tag} {review['verdict'].strip()}")

    if findings:
        rows = []
        for i, finding in enumerate(findings, 1):
            url = urls.get(i)
            link = f"[▶]({url})" if url else f"- `{location(finding)}`"
            rows.append(f"{i}. {label(finding)} {link}")
        parts += ["## Findings", "\n".join(rows)]
        unplaced = [
            f"**{i}. {finding['title']}** (`{location(finding)}`)\n\n{prose(finding)}"
            for i, finding in enumerate(findings, 1)
            if not urls.get(i)
        ]
        parts += unplaced
        parts.append(fix_prompt(findings))

    bullets = "\n".join(f"- {bullet.strip()}" for bullet in review["bullets"])
    parts += ["### Summary", f"{review['summary'].strip()}\n{bullets}"]
    if review.get("notes"):
        parts.append(review["notes"].strip())
    if review.get("diagram"):
        parts.append(
            "<details open><summary><h3>Diagram</h3></summary>\n\n"
            f"```mermaid\n{review['diagram'].strip()}\n```\n\n</details>"
        )

    subject = commit["subject"]
    if len(subject) > 40:
        subject = subject[:40] + "..."
    subject = subject.replace("[", "(").replace("]", ")").replace('"', "'")
    parts.append(
        f"<sub>Reviews ({rounds}) · Last reviewed commit: "
        f'["{subject}"]({commit["url"]}) · '
        "Reviewed locally with the greptile skill in Claude Code</sub>"
    )
    return "\n\n".join(parts)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("review", help="path to review.json")
    parser.add_argument("--pr", type=int, help="PR number (default: current branch's PR)")
    parser.add_argument("--dry-run", action="store_true", help="print, do not post")
    args = parser.parse_args()

    with open(args.review) as handle:
        review = json.load(handle)
    validate(review)

    repo = gh_json("repo", "view", "--json", "nameWithOwner")["nameWithOwner"]
    pr_args = [str(args.pr)] if args.pr else []
    pr = gh_json("pr", "view", *pr_args, "--json", "number,headRefOid,url,state")
    number, sha = pr["number"], pr["headRefOid"]
    head = gh_json("api", f"repos/{repo}/commits/{sha}")
    commit = {
        "subject": head["commit"]["message"].split("\n")[0],
        "url": head["html_url"],
    }
    login = gh_json("api", "user")["login"]

    files = {
        item["filename"]: commentable_lines(item.get("patch"))
        for item in gh_pages(f"repos/{repo}/pulls/{number}/files?per_page=100")
    }

    urls, anchors, warnings = {}, {}, []
    for i, finding in enumerate(review["findings"], 1):
        if finding.get("existing_url"):
            urls[i] = finding["existing_url"]
            continue
        anchor, reason = place(finding, files)
        if anchor:
            anchors[i] = {**anchor, "body": inline_body(finding)}
        else:
            warnings.append(f"finding {i} ({finding['title']}): {reason}; summary only")

    previous = None
    for comment in gh_pages(f"repos/{repo}/issues/{number}/comments?per_page=100"):
        if comment["user"]["login"] == login and SUMMARY_MARKER in comment["body"]:
            previous = comment
    rounds = 1
    if previous:
        match = re.search(r"reviews:(\d+)", previous["body"])
        rounds = int(match.group(1)) + 1 if match else 2

    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)

    if args.dry_run:
        print(f"DRY RUN - PR #{number} ({pr['state']}) at {sha[:8]}, review round {rounds}")
        print(f"summary comment: {'update ' + previous['html_url'] if previous else 'create'}")
        for i, anchor in anchors.items():
            start = anchor.get("start_line")
            span = f"{start}-{anchor['line']}" if start else anchor["line"]
            print(f"\n----- inline comment {i}: {anchor['path']}:{span}\n{anchor['body']}")
        placeholder = {i: "(inline comment link)" for i in anchors}
        print("\n----- summary comment")
        print(summary_body(review, {**urls, **placeholder}, rounds, commit))
        return

    if anchors:
        posted = gh_json(
            "api",
            f"repos/{repo}/pulls/{number}/reviews",
            body={"commit_id": sha, "event": "COMMENT", "comments": list(anchors.values())},
        )
        comments = gh_pages(
            f"repos/{repo}/pulls/{number}/reviews/{posted['id']}/comments?per_page=100"
        )
        for i, anchor in anchors.items():
            heading = label(review["findings"][i - 1])
            for comment in comments:
                if comment["path"] == anchor["path"] and comment["body"].startswith(heading):
                    urls[i] = comment["html_url"]

    body = {"body": summary_body(review, urls, rounds, commit)}
    if previous:
        result = gh_json(
            "api", "-X", "PATCH", f"repos/{repo}/issues/comments/{previous['id']}", body=body
        )
    else:
        result = gh_json("api", f"repos/{repo}/issues/{number}/comments", body=body)
    print(f"Posted {len(anchors)} inline comment(s) and the summary: {result['html_url']}")


if __name__ == "__main__":
    main()
