"""
Build per-row n-gram Bloom signatures (BLOB), multiprocess CPU build.

  uv run python scripts/duckdb/06_prepare_lines_with_id.py
  uv run python scripts/duckdb/07_build_bloom_filter.py --workers 16
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bloom_ngram import bloom_from_text
from config import DB_PATH, apply_session_settings

_W_N = 3
_W_M = 1024
_W_K = 3


def _init_worker(n: int, m_bits: int, k: int) -> None:
    global _W_N, _W_M, _W_K
    _W_N, _W_M, _W_K = n, m_bits, k


def _work_row(item: tuple[int, str | None]) -> tuple[int, bytes]:
    rid, line = item
    text = "" if line is None else str(line)
    return int(rid), bloom_from_text(text, n=_W_N, m_bits=_W_M, k=_W_K)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Bloom n-gram signatures")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--table", default="raw_lines")
    parser.add_argument("--n", type=int, default=3)
    parser.add_argument("--m-bits", type=int, default=1024)
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--batch-size", type=int, default=50000)
    parser.add_argument("--workers", type=int, default=0, help="0 = min(16, cpu_count)")
    args = parser.parse_args()

    if args.m_bits % 64 != 0:
        raise SystemExit("--m-bits must be multiple of 64")

    workers = args.workers or min(16, os.cpu_count() or 8)
    con = duckdb.connect(str(Path(args.db)))
    apply_session_settings(con)

    cols = {
        r[0]
        for r in con.execute(
            """
            SELECT column_name FROM information_schema.columns
            WHERE table_name = ?
            """,
            [args.table],
        ).fetchall()
    }
    if "id" not in cols or "line" not in cols:
        raise SystemExit("Need id+line columns. Run 06_prepare_lines_with_id.py first.")

    limbs_n = args.m_bits // 64
    out = f"{args.table}_bloom"

    t0 = time.perf_counter()
    con.execute(f"DROP TABLE IF EXISTS {out}")
    con.execute("DROP TABLE IF EXISTS bloom_meta")
    con.execute(f"CREATE TABLE {out} (id BIGINT, sig BLOB)")
    con.execute(
        """
        CREATE TABLE bloom_meta (
            source_table VARCHAR,
            n INTEGER,
            m_bits INTEGER,
            k INTEGER,
            limbs INTEGER
        )
        """
    )
    con.execute(
        "INSERT INTO bloom_meta VALUES (?, ?, ?, ?, ?)",
        [args.table, args.n, args.m_bits, args.k, limbs_n],
    )

    total = con.execute(f"SELECT count(*) FROM {args.table}").fetchone()[0]
    print(
        f"Building Bloom for {total:,} rows "
        f"(n={args.n}, m={args.m_bits}, k={args.k}, workers={workers})"
    )

    min_id, max_id = con.execute(f"SELECT min(id), max(id) FROM {args.table}").fetchone()
    done = 0
    start = min_id
    insert_sql = f"INSERT INTO {out} VALUES (?, ?)"

    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init_worker,
        initargs=(args.n, args.m_bits, args.k),
    ) as pool:
        while start <= max_id:
            end = start + args.batch_size - 1
            rows = con.execute(
                f"""
                SELECT id, line FROM {args.table}
                WHERE id BETWEEN ? AND ?
                ORDER BY id
                """,
                [start, end],
            ).fetchall()
            if rows:
                payload = list(pool.map(_work_row, rows, chunksize=128))
                con.executemany(insert_sql, payload)
                done += len(rows)
                elapsed = time.perf_counter() - t0
                rate = done / elapsed if elapsed else 0
                print(f"  {done:,}/{total:,} ({rate:,.0f} rows/s)")
            start = end + 1

    con.execute(f"CREATE INDEX IF NOT EXISTS idx_{out}_id ON {out} (id)")
    con.execute("CHECKPOINT")
    print(f"Done in {time.perf_counter() - t0:.2f}s → table {out}")
    con.close()


if __name__ == "__main__":
    main()
