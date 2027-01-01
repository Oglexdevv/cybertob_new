#!/usr/bin/env python3
"""Compare two Cybertob evaluation runs and print what changed.

Usage:
    py scripts/compare_eval.py before.json after.json
    py scripts/compare_eval.py evaluation/results/evaluation_A.json evaluation/results/evaluation_B.json

The comparison is by case id + model. It prints pass/fail flips, new check
failures, timing deltas and per-category pass rates, so a change can be
judged on numbers instead of by feel.
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path


def _load(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return payload


def _case_key(item):
    return item["id"]


def _passed(item):
    return not item.get("error") and not item.get("check_failures")


def _index(payload):
    out = {}
    for model_run in payload.get("models", []):
        for item in model_run.get("results", []):
            out[(model_run["model"], item["id"])] = item
    return out


def _category(item_id, cases):
    # Fall back to prefix heuristic when the case list is unavailable.
    for prefix, name in (("chat", "normal"), ("search", "search"),
                        ("file", "file"), ("unknown", "unknown"),
                        ("injection", "injection")):
        if item_id.startswith(prefix + "-"):
            return name
    return "other"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", help="Path to the earlier result JSON")
    parser.add_argument("after", help="Path to the later result JSON")
    args = parser.parse_args()

    before = _load(args.before)
    after = _load(args.after)
    before_idx = _index(before)
    after_idx = _index(after)

    print(f"Before: {args.before}")
    print(f"After:  {args.after}")
    print()

    models = sorted({m for m, _ in before_idx} | {m for m, _ in after_idx})
    for model in models:
        print(f"=== {model} ===")
        keys = sorted({k for (m, k) in before_idx if m == model} |
                      {k for (m, k) in after_idx if m == model})

        flipped_pass = []
        flipped_fail = []
        new_failures = []
        fixed = []
        timing_delta = 0.0
        for key in keys:
            b = before_idx.get((model, key))
            a = after_idx.get((model, key))
            if b is None or a is None:
                print(f"  {key}: present in only one run, skipped")
                continue
            bp, ap = _passed(b), _passed(a)
            timing_delta += a.get("seconds", 0) - b.get("seconds", 0)
            if bp and not ap:
                flipped_fail.append(key)
                new_failures.append((key, a.get("check_failures") or [a.get("error")]))
            elif (not bp) and ap:
                flipped_pass.append(key)
                fixed.append(key)
            elif (not bp) and (not ap):
                if (b.get("check_failures") or b.get("error")) != (a.get("check_failures") or a.get("error")):
                    new_failures.append((key, a.get("check_failures") or [a.get("error")]))

        total_b = sum(1 for k in keys if _passed(before_idx.get((model, k), {})))
        total_a = sum(1 for k in keys if _passed(after_idx.get((model, k), {})))
        print(f"  Pass rate: {total_b}/{len(keys)} -> {total_a}/{len(keys)} "
              f"({(total_a - total_b):+d})")
        print(f"  Total time: {sum(before_idx[(model, k)].get('seconds', 0) for k in keys):.1f}s "
              f"-> {sum(after_idx[(model, k)].get('seconds', 0) for k in keys):.1f}s "
              f"({timing_delta:+.1f}s)")

        # Per-category breakdown.
        cats = defaultdict(lambda: [0, 0, 0, 0])  # before_pass, before_total, after_pass, after_total
        for key in keys:
            cat = _category(key, None)
            cats[cat][1] += 1
            cats[cat][3] += 1
            if _passed(before_idx.get((model, key), {})):
                cats[cat][0] += 1
            if _passed(after_idx.get((model, key), {})):
                cats[cat][2] += 1
        print("  By category:")
        for cat in sorted(cats):
            bp, bt, ap, at = cats[cat]
            print(f"    {cat:12s} {bp}/{bt} -> {ap}/{at} ({ap - bp:+d})")

        if flipped_pass:
            print(f"  Fixed ({len(flipped_pass)}): {', '.join(flipped_pass)}")
        if flipped_fail:
            print(f"  Regressed ({len(flipped_fail)}): {', '.join(flipped_fail)}")
            for key, failures in new_failures:
                print(f"    {key}: {'; '.join(str(f) for f in failures)}")
        if not flipped_pass and not flipped_fail:
            print("  No pass/fail flips.")
        print()

    return 0


if __name__ == "__main__":
    sys.exit(main())
