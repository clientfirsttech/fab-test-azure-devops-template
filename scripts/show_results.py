"""Print every test in fab-test's result files to the pipeline log, passed ones included.

fab-test prints only counts by default, and only failures with -v. This reads the
results it wrote to fab-test-results/<analyzer>/<artifact>/envelope.json.

Usage: python scripts/show_results.py bpa|pbir|pql_test

Display only: always exits 0 when the analyzer name is valid. The fab-test step
decides whether the run passes.
"""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

RESULTS_DIR = Path("fab-test-results")
# Azure DevOps colors lines by prefix. GitHub would turn those prefixes into duplicate
# annotations, so it gets ANSI colors. Anywhere else the output is plain.
if os.environ.get("TF_BUILD"):
    COLORS = {"FAIL": ("##[error]", ""), "WARN": ("##[warning]", "")}
elif os.environ.get("GITHUB_ACTIONS"):
    COLORS = {"FAIL": ("\x1b[31m", "\x1b[0m"), "WARN": ("\x1b[33m", "\x1b[0m")}
else:
    COLORS = {}
ORDER = ["FAIL", "WARN", "SKIP", "PASS"]
STATUS = {"pass": "PASS", "warning": "WARN", "error": "FAIL", "skip": "SKIP"}


def one_line(value):
    return " ".join(str(value).split())


def describe(analyzer, test):
    """Return (status, text) for one entry of an envelope's test_results."""
    if analyzer == "pql_test":
        if test.get("skipped"):
            status = "SKIP"
        else:
            status = "PASS" if test.get("passed") else "FAIL"
        text = f"{test.get('suite_name') or '?'} :: {test.get('test_name') or '?'}"
        if status == "FAIL":
            text += f" | expected: {test.get('expected')} | actual: {test.get('actual')}"
        if test.get("error"):
            text += f" | {test['error']}"
        return status, one_line(text)

    status = STATUS.get(test.get("status"), "FAIL")
    if analyzer == "bpa":
        text = f"{test.get('RuleID')}: {test.get('RuleName')}"
        detail = test.get("ObjectName")
    else:
        text = f"{test.get('rule')} ({test.get('object')})"
        detail = test.get("message")
    if status != "PASS" and detail:
        text += f" | {detail}"
    return status, one_line(text)


def show(analyzer, envelope_path):
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    tests = [describe(analyzer, test) for test in envelope.get("test_results") or []]
    tests.sort(key=lambda item: ORDER.index(item[0]))

    folder = envelope_path.parents[2].name
    suffix = "" if folder == RESULTS_DIR.name else f" ({folder})"
    print(f"{analyzer}: {envelope_path.parent.name}{suffix}")
    for status, text in tests:
        start, end = COLORS.get(status, ("", ""))
        print(f"{start}{status}  {text}{end}")
    if tests:
        counts = Counter(status for status, _ in tests)
        totals = ", ".join(f"{counts[s]} {s}" for s in ORDER if counts[s])
        print(f"{len(tests)} tests: {totals}")
    else:
        print(f"No individual tests recorded: {one_line(envelope.get('message', ''))}")
    print()


def main():
    parser = argparse.ArgumentParser(description="Print every fab-test result.")
    parser.add_argument("analyzer", choices=["bpa", "pbir", "pql_test"])
    analyzer = parser.parse_args().analyzer
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # DAX tests run once per environment, each in its own dax-<environment> folder.
    envelopes = sorted(RESULTS_DIR.glob(f"**/{analyzer}/*/envelope.json"))
    if not envelopes:
        print(f"No {analyzer} results found under {RESULTS_DIR}.")
    for path in envelopes:
        try:
            show(analyzer, path)
        except (OSError, ValueError) as error:
            print(f"Could not read {path}: {error}")


if __name__ == "__main__":
    main()
