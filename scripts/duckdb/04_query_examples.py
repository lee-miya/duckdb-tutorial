"""
Run representative queries with timing + optional EXPLAIN ANALYZE.

  python scripts/duckdb/04_query_examples.py --mode equality --value some_line
  python scripts/duckdb/04_query_examples.py --mode contains --value keyword --explain
  python scripts/duckdb/04_query_examples.py --mode parquet-equality --value some_line
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import DB_PATH, PARQUET_FILE, apply_session_settings, sql_path


def timed(con, sql: str, explain: bool) -> None:
    if explain:
        plan = con.execute(f"EXPLAIN ANALYZE {sql}").fetchall()
        for row in plan:
            print(row[0] if len(row) == 1 else row)
    t0 = time.perf_counter()
    rel = con.execute(sql)
    rows = rel.fetchall()
    elapsed = time.perf_counter() - t0
    preview = rows[:5]
    print(f"time={elapsed:.3f}s rows_returned={len(rows)} preview={preview}")


def main() -> None:
    parser = argparse.ArgumentParser(description="DuckDB query examples / microbench")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--table", default="raw_lines")
    parser.add_argument(
        "--mode",
        required=True,
        choices=["equality", "prefix", "contains", "count", "sample", "parquet-equality", "parquet-contains"],
    )
    parser.add_argument("--value", default="")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--explain", action="store_true")
    args = parser.parse_args()

    con = duckdb.connect(str(Path(args.db)), read_only=True)
    apply_session_settings(con)
    pq = sql_path(PARQUET_FILE)
    v = args.value.replace("'", "''")

    modes = {
        "equality": f"SELECT line FROM {args.table} WHERE line = '{v}' LIMIT {args.limit}",
        "prefix": f"SELECT line FROM {args.table} WHERE line LIKE '{v}%' LIMIT {args.limit}",
        "contains": f"SELECT count(*) FROM {args.table} WHERE contains(line, '{v}')",
        "count": f"SELECT count(*) FROM {args.table}",
        "sample": f"SELECT line FROM {args.table} USING SAMPLE 0.1% (BERNOULLI) LIMIT {args.limit}",
        "parquet-equality": f"SELECT line FROM read_parquet('{pq}') WHERE line = '{v}' LIMIT {args.limit}",
        "parquet-contains": f"SELECT count(*) FROM read_parquet('{pq}') WHERE contains(line, '{v}')",
    }
    sql = modes[args.mode]
    print(f"SQL: {sql}")
    timed(con, sql, args.explain)
    con.close()


if __name__ == "__main__":
    main()
