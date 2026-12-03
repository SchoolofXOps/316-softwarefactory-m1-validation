#!/usr/bin/env python3
"""sampling_math.py: what one-in-N sampling buys, in numbers.

The factory reads the k-th autonomous merge of a class when k is a multiple of N
(factory/autonomy.py sample_due). If bad changes arrive at rate p and their position is not tied
to the counter, each bad change is read with probability 1/N. Over k merges:

  P(a bad change merged and none was read) = (1 - p/N)^k - (1 - p)^k
  expected merges until a bad change is read = N / p

The schedule is deterministic on purpose: the same history always picks the same change, so the
audit can be tested and replayed. The cost is that it is predictable. Someone who knows the
counter knows which change will be read; the revert rule, not the audit, is the control for that.

Usage: sampling_math.py [--k 20]
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factory"))
import autonomy  # noqa: E402


def p_bad_unread(k, p, n):
    return (1 - p / n) ** k - (1 - p) ** k


def merges_until_seen(p, n):
    return float("inf") if p <= 0 else n / p


def table(ns=(1, 2, 5, 10), ps=(0.01, 0.05, 0.10), k=20):
    rows = []
    for n in ns:
        for p in ps:
            rows.append({
                "every": n,
                "bad_rate": p,
                "sampled_of_20": sum(1 for i in range(1, k + 1) if autonomy.sample_due(i, n)),
                "p_bad_unread": p_bad_unread(k, p, n),
                "merges_until_seen": merges_until_seen(p, n),
            })  # fmt: skip
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--k", type=int, default=20)
    args = parser.parse_args(argv)
    print(f"{'1 in N':>6} {'bad rate':>9} {'read of ' + str(args.k):>10} "
          f"{'P(bad, none read)':>18} {'merges to see one':>18}")  # fmt: skip
    for r in table(k=args.k):
        print(f"{r['every']:>6} {r['bad_rate']:>9.0%} {r['sampled_of_20']:>10} "
              f"{r['p_bad_unread']:>18.1%} {r['merges_until_seen']:>18.0f}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
