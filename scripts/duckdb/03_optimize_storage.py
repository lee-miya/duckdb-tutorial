"""
Post-import storage helpers: vacuum/checkpoint, optional index, Parquet refresh.

  python scripts/duckdb/03_optimize_storage.py
  python scripts/duckdb/03_optimize_storage.py --create-index --table raw_lines
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import DB_PATH, PARQUET_FILE, apply_session_settings, ensure_dirs, sql_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Optimize DuckDB storage after import")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--table", default="raw_lines")
    parser.add_argument("--create-index", action="store_true")
    parser.add_argument("--drop-index", action="store_true")
    parser.add_argument("--export-parquet", action="store_true", default=True)
    parser.add_argument("--no-export-parquet", action="store_true")
    args = parser.parse_args()

    ensure_dirs()
    con = duckdb.connect(str(Path(args.db)))
    apply_session_settings(con)

    exists = con.execute(
        """
        SELECT count(*) FROM information_schema.tables
        WHERE table_name = ?
        """,
        [args.table],
    ).fetchone()[0]
    if not exists:
        raise SystemExit(f"Table not found: {args.table}")

    if args.drop_index:
        con.execute(f"DROP INDEX IF EXISTS idx_{args.table}_line")
        print("Index dropped (if existed)")

    if args.create_index:
        t0 = time.perf_counter()
        con.execute(f"CREATE INDEX IF NOT EXISTS idx_{args.table}_line ON {args.table} (line)")
        print(f"Index ready in {time.perf_counter() - t0:.2f}s")

    if args.export_parquet and not args.no_export_parquet:
        t1 = time.perf_counter()
        out = sql_path(PARQUET_FILE)
        if PARQUET_FILE.exists():
            PARQUET_FILE.unlink()
        con.execute(
            f"""
            COPY (SELECT line FROM {args.table})
            TO '{out}'
            (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 122880)
            """
        )
        print(f"Parquet refreshed: {out} ({time.perf_counter() - t1:.2f}s)")

    t2 = time.perf_counter()
    con.execute("CHECKPOINT")
    print(f"CHECKPOINT in {time.perf_counter() - t2:.2f}s")
    size_rows = con.execute("PRAGMA database_size").fetchall()
    size_cols = [d[0] for d in con.description]
    print(" | ".join(size_cols))
    for r in size_rows:
        print(" | ".join(str(x) for x in r))
    con.close()


if __name__ == "__main__":
    main()
