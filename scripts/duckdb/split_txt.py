"""
Split a large single-column TXT into N chunks for better parallel CSV ingest.

  python scripts/duckdb/split_txt.py --input D:/raw/big.txt --parts 16 --out-dir data/raw/parts
"""

from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Split TXT by lines into N parts")
    parser.add_argument("--input", required=True)
    parser.add_argument("--parts", type=int, default=16)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()

    src = Path(args.input)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.parts < 2:
        raise SystemExit("--parts must be >= 2")

    # Count lines first (one pass) for even splits
    with src.open("rb") as f:
        total = sum(1 for _ in f)
    per = max(1, (total + args.parts - 1) // args.parts)
    print(f"lines={total:,} parts={args.parts} ~{per:,} lines/part")

    writers = []
    try:
        for i in range(args.parts):
            p = out_dir / f"{src.stem}_part{i:02d}.txt"
            writers.append(p.open("wb"))

        idx = 0
        with src.open("rb") as f:
            for n, line in enumerate(f):
                if n > 0 and n % per == 0 and idx + 1 < args.parts:
                    idx += 1
                writers[idx].write(line)
    finally:
        for w in writers:
            w.close()

    print(f"Wrote parts under {out_dir.resolve()}")


if __name__ == "__main__":
    main()
