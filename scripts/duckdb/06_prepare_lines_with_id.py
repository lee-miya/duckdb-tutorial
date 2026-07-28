"""
Ensure raw_lines has a stable BIGINT id column for bloom / n-gram indexing.

  uv run python scripts/duckdb/06_prepare_lines_with_id.py
  uv run python scripts/duckdb/06_prepare_lines_with_id.py --table raw_lines
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import DB_PATH, apply_session_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="Add BIGINT id to lines table")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--table", default="raw_lines")
    args = parser.parse_args()

    con = duckdb.connect(str(Path(args.db)))
    apply_session_settings(con)

    cols = {
        r[0]
        for r in con.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = ?
            """,
            [args.table],
        ).fetchall()
    }
    if not cols:
        raise SystemExit(f"Table not found: {args.table}. Import data first.")

    if "id" in cols and "line" in cols:
        n = con.execute(f"SELECT count(*) FROM {args.table}").fetchone()[0]
        print(f"Table {args.table} already has id+line, rows={n:,}")
        con.close()
        return

    if "line" not in cols:
        raise SystemExit(f"Table {args.table} has no 'line' column: {sorted(cols)}")

    t0 = time.perf_counter()
    tmp = f"{args.table}_with_id"
    con.execute(f"DROP TABLE IF EXISTS {tmp}")
    con.execute(
        f"""
        CREATE TABLE {tmp} AS
        SELECT row_number() OVER ()::BIGINT AS id, line::VARCHAR AS line
        FROM {args.table}
        """
    )
    con.execute(f"DROP TABLE {args.table}")
    con.execute(f"ALTER TABLE {tmp} RENAME TO {args.table}")
    con.execute("CHECKPOINT")
    n = con.execute(f"SELECT count(*) FROM {args.table}").fetchone()[0]
    print(f"Prepared {args.table} with id in {time.perf_counter() - t0:.2f}s, rows={n:,}")
    con.close()


if __name__ == "__main__":
    main()
