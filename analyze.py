"""Reproduce the two-review comparison from the saved decisions, offline."""

import argparse
import csv
from collections import Counter, defaultdict
from itertools import combinations, product
from operator import itemgetter
from pathlib import Path
from statistics import mean

RUNS = tuple(product(("Astra", "Opus", "Neon"), ("A", "B")))
DATA = Path(__file__).resolve().parent / "data"


def read_table(name):
    with (DATA / name).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def index(rows, *columns):
    get_key = itemgetter(*columns)
    result = {}
    for row in rows:
        key = get_key(row)
        if key in result or any(not row[c] for c in columns):
            raise ValueError(f"Duplicate or empty key for {columns} at {key}")
        result[key] = row
    return result


def validate(patches, issues, reviews, decisions, judge):
    """Distinguish a missing review or judgment from a recorded miss."""
    index(patches.values(), "pr_url")
    if patches.keys() != {i["case"] for i in issues.values()}:
        raise ValueError("Check patch IDs and issue coverage")
    session = itemgetter("case", "model", "run")
    counts = Counter(map(session, reviews))
    if counts.keys() != {(case, *run) for case in patches for run in RUNS}:
        raise ValueError("Expected two reviews per model per patch")
    for r in reviews:
        if r["kind"] == "clean":
            if counts[session(r)] != 1 or r["comment_id"] or r["finding"]:
                raise ValueError(f"Unexpected finding in clean review {session(r)}")
        elif r["kind"] not in {"bug", "scope"} or not r["finding"]:
            raise ValueError(f"Invalid finding in review {session(r)}")

    comments = index((r for r in reviews if r["kind"] != "clean"), "comment_id")
    expected = {
        (c, uid) for c, r in comments.items() for uid, i in issues.items() if r["case"] == i["case"]
    }
    if decisions.keys() != expected:
        raise ValueError("Expected one decision per comment and issue on the same PR")
    for (comment, issue), d in decisions.items():
        if d["case"] != comments[comment]["case"]:
            raise ValueError(f"Wrong case for comment {comment}")
        if judge not in d:
            raise ValueError(f"Unknown judge {judge!r}")
        for column in {"kimi", "astra", judge}:
            if d[column] not in {"0", "1"}:
                raise ValueError(f"Expected 0 or 1 for {column}, comment {comment}, issue {issue}")


def hits_by_run(reviews, decisions, judge):
    # Unique issue IDs let us pool PRs. Multiple comments can match the same issue.
    runs = {r["comment_id"]: (r["model"], r["run"]) for r in reviews if r["comment_id"]}
    hits = {run: set() for run in RUNS}
    for (comment, issue), d in decisions.items():
        if d[judge] == "1":
            hits[runs[comment]].add(issue)
    return hits


def pair_scores(hits, targets):
    """The 15 pairs of runs give one sample per repeat and four per mixed pair."""
    runs = [(model, hits[model, run] & targets) for model, run in RUNS]
    samples = defaultdict(list)
    for (left, a), (right, b) in combinations(runs, 2):
        samples[left, right].append((len(a & b), len(a ^ b), len(a | b)))
    return {pair: tuple(map(mean, zip(*rows))) for pair, rows in samples.items()}


def averages(scores):
    same = mean(total for (a, b), (_, _, total) in scores.items() if a == b)
    mixed = mean(total for (a, b), (_, _, total) in scores.items() if a != b)
    return same, mixed, mixed - same


def report(label, targets, hits):
    print(f"\n{label} ({len(targets)} issues)")
    scores = pair_scores(hits, targets)
    print(f"{'Pair':16} {'Both':>8} {'Only one':>10} {'Total':>8}")
    for a, b in sorted(scores, key=lambda pair: pair[0] != pair[1]):
        both, one, total = scores[a, b]
        print(f"{a + ' + ' + b:16} {both:8g} {one:10g} {total:8g}")
    same, mixed, gap = averages(scores)
    print(f"Same model {same:.2f}    Different models {mixed:.2f}    Difference {gap:+.2f}")
    common = targets.intersection(*hits.values())
    missed = targets.difference(*hits.values())
    print(f"All six caught {len(common)}    All missed {len(missed)}    "
          f"Disagreed on {len(targets - common - missed)}")


def inspect_issue(issue, patch, reviews, decisions, judge):
    uid = issue["issue_id"]
    print(f"{uid}  {issue['severity']}  {issue['source']}\n{patch['pr_url']}\n{issue['location']}")
    print(f"\n{issue['reference']}")
    columns = dict.fromkeys(["kimi", "astra", judge])
    for r in reviews:
        if r["case"] != patch["case"]:
            continue
        print(f"\n{r['model']} {r['run']}  {r['kind']}")
        comment = r["comment_id"]
        if comment:
            d = decisions[comment, uid]
            print(f"Comment {comment}  {r['finding']}")
            print("  ".join(f"{key}={d[key]}" for key in columns))
            print(f"Kimi's original reason: {d['kimi_reason']}")


def argument_parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="To use your own judgments, add a column named mine to data/judgments.csv, "
        "fill every row with 0 or 1 and run python3 analyze.py --judge mine.",
    )
    parser.add_argument("--judge", default="kimi", help="judge column (default: kimi, alternative: astra)")
    parser.add_argument("--issue", help="inspect one issue and its reviews, e.g. vb-1066")
    parser.add_argument("--override", action="append", nargs=3, default=[],
                        metavar=("COMMENT", "ISSUE", "MATCH"),
                        help="replace a decision with 0 or 1 for this run (repeatable)")
    parser.add_argument("--exclude-repo", action="append", default=[], help="omit owner/repo (repeatable)")
    parser.add_argument("--severity", nargs="+", help="keep only these priorities, e.g. P1 P2")
    return parser


def report_study(patches, labels, reviews, decisions, judge):
    cases = {i["case"] for i in labels.values()}
    linked = {uid for uid, i in labels.items() if i["source"] == "later-fix"}
    extra = set(labels) - linked
    clean = sum(r["kind"] == "clean" for r in reviews)
    print(f"Full study: {len(patches)} PRs, {len(patches) * len(RUNS)} reviews, "
          f"{len(reviews) - clean} findings, {clean} clean verdicts, {len(decisions)} decisions")
    print(f"Selection: {len(cases)} PRs, {len(labels)} issues, {len(extra)} from tools and models "
          f"({sum(labels[uid]['severity'] == 'P2' for uid in extra)} P2). Judge: {judge}")
    hits = hits_by_run(reviews, decisions, judge)
    if linked:
        report("Linked to later fixes or reverts", linked, hits)
        if judge != "astra":
            original = hits_by_run(reviews, decisions, "astra")
            difference = averages(pair_scores(original, linked))[2]
            disputed = {uid for run in RUNS for uid in (hits[run] ^ original[run]) & linked}
            print(f"Astra cross-check: {difference:+.2f}    Disputed issues: {', '.join(sorted(disputed)) or 'none'}")
    report("All selected sources", set(labels), hits)


def main():
    parser = argument_parser()
    args = parser.parse_args()
    patches = index(read_table("patches.csv"), "case")
    issues = index(read_table("issues.csv"), "issue_id")
    reviews = read_table("reviews.csv")
    decisions = index(read_table("judgments.csv"), "comment_id", "issue_id")
    validate(patches, issues, reviews, decisions, args.judge)

    unknown = set(args.exclude_repo) - {p["repo"] for p in patches.values()}
    if unknown:
        parser.error(f"Unknown repositories: {sorted(unknown)}")
    priorities = {i["severity"] for i in issues.values()}
    if args.severity and not set(args.severity) <= priorities:
        parser.error("Unknown severity in this sample")
    labels = {
        uid: i for uid, i in issues.items()
        if patches[i["case"]]["repo"] not in args.exclude_repo
        and (not args.severity or i["severity"] in args.severity)
    }
    if not labels:
        parser.error("No issues in this selection")
    for comment, uid, value in args.override:
        if (comment, uid) not in decisions or uid not in labels or value not in {"0", "1"}:
            parser.error("Use a selected comment and issue pair followed by 0 or 1")
        row = decisions[comment, uid]
        print(f"Override {args.judge} for comment {comment}, {uid}: {row[args.judge]} -> {value}")
        row[args.judge] = value
    if args.issue:
        if args.issue not in labels:
            parser.error("Unknown issue in this selection")
        issue = labels[args.issue]
        inspect_issue(issue, patches[issue["case"]], reviews, decisions, args.judge)
        return

    report_study(patches, labels, reviews, decisions, args.judge)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, csv.Error) as error:
        raise SystemExit(f"Cannot analyze data: {error}") from error
