"""
Bulk-import a single-column multi-line TXT into DuckDB, then export Parquet.

Example:
  python scripts/duckdb/02_import_single_column_txt.py --input data/raw/data.txt
  python scripts/duckdb/02_import_single_column_txt.py --input D:/duckdb_data/raw/*.txt --table raw_lines
"""

from __future__ import annotations

import argparse
import glob
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import DB_PATH, PARQUET_FILE, apply_session_settings, ensure_dirs, sql_path


def resolve_inputs(pattern: str) -> list[str]:
    paths = sorted(glob.glob(pattern)) or sorted(glob.glob(str(Path(pattern))))
    if not paths and Path(pattern).is_file():
        paths = [pattern]
    if not paths:
        raise FileNotFoundError(f"No input files matched: {pattern}")
    return [sql_path(Path(p).resolve()) for p in paths]


def main() -> None:
    parser = argparse.ArgumentParser(description="Import single-column TXT into DuckDB")
    parser.add_argument("--input", required=True, help="File or glob, e.g. data/raw/*.txt")
    parser.add_argument("--table", default="raw_lines", help="Target table name")
    parser.add_argument("--db", default=str(DB_PATH), help="Persistent DuckDB path")
    parser.add_argument("--max-line-size", type=int, default=10 * 1024 * 1024)
    parser.add_argument(
        "--delim",
        default=",",
        help="Field delimiter. For one-value-per-line TXT with no commas, keep default ','. "
        "If values contain commas, use a char that never appears (e.g. \\x1f).",
    )
    parser.add_argument(
        "--encoding",
        default=None,
        help="Source file encoding for read_csv (e.g. utf-8, gbk). "
        "Requires DuckDB encodings extension for many non-UTF8 codecs. "
        "Prefer converting with 10_convert_to_utf8.py for huge dirty files.",
    )
    parser.add_argument(
        "--ignore-errors",
        action="store_true",
        help="Skip malformed rows (newline/quote/cast issues) instead of aborting",
    )
    parser.add_argument(
        "--strict-mode",
        choices=("true", "false"),
        default="false",
        help="DuckDB CSV strict_mode (default: false; more tolerant of dirty TXT)",
    )
    parser.add_argument("--no-parquet", action="store_true", help="Skip Parquet export")
    parser.add_argument("--create-index", action="store_true", help="Create equality index on line")
    args = parser.parse_args()

    ensure_dirs()
    files = resolve_inputs(args.input)
    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)

    print(f"DB: {db}")
    print(f"Files ({len(files)}):")
    for f in files[:10]:
        print(f"  - {f}")
    if len(files) > 10:
        print(f"  ... +{len(files) - 10} more")

    con = duckdb.connect(str(db))
    apply_session_settings(con)

    file_list_sql = "[" + ", ".join(f"'{f}'" for f in files) + "]"
    delim_sql = args.delim.encode("utf-8").decode("unicode_escape")
    if delim_sql == "":
        raise SystemExit("--delim cannot be empty")
    delim_lit = delim_sql.replace("'", "''")
    t0 = time.perf_counter()

    if args.encoding:
        # Optional: INSTALL/LOAD encodings for non-UTF8 (no-op if already present).
        try:
            con.execute("INSTALL encodings")
            con.execute("LOAD encodings")
        except Exception as ex:
            print(f"note: encodings extension not loaded ({ex}); utf-8 usually needs no extension")

    con.execute(f"DROP TABLE IF EXISTS {args.table}")
    # One physical line -> one VARCHAR. Prefer read_csv over COPY for dirty TXT
    # (encoding / ignore_errors / strict_mode / max_line_size).
    extra = []
    if args.encoding:
        enc = args.encoding.replace("'", "''")
        extra.append(f"encoding := '{enc}'")
    if args.ignore_errors:
        extra.append("ignore_errors := true")
    extra.append(f"strict_mode := {args.strict_mode}")
    extra_sql = (",\n            " + ",\n            ".join(extra)) if extra else ""

    con.execute(
        f"""
        CREATE TABLE {args.table} AS
        SELECT line
        FROM read_csv(
            {file_list_sql},
            header := false,
            columns := {{'line': 'VARCHAR'}},
            delim := '{delim_lit}',
            quote := '',
            escape := '',
            parallel := true,
            auto_detect := false,
            max_line_size := {args.max_line_size}{extra_sql}
        )
        """
    )
    con.execute("CHECKPOINT")
    elapsed_import = time.perf_counter() - t0

    stats = con.execute(
        f"""
        SELECT
            count(*)::BIGINT AS row_count,
            round(avg(length(line)), 2) AS avg_len,
            max(length(line))::BIGINT AS max_len
        FROM {args.table}
        """
    ).fetchone()
    print(f"Import done in {elapsed_import:.2f}s | rows={stats[0]:,} avg_len={stats[1]} max_len={stats[2]}")

    if args.create_index:
        t1 = time.perf_counter()
        con.execute(f"CREATE INDEX IF NOT EXISTS idx_{args.table}_line ON {args.table} (line)")
        con.execute("CHECKPOINT")
        print(f"Index created in {time.perf_counter() - t1:.2f}s")

    if not args.no_parquet:
        t2 = time.perf_counter()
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
        print(f"Parquet exported to {out} in {time.perf_counter() - t2:.2f}s")

    size_rows = con.execute("PRAGMA database_size").fetchall()
    size_cols = [d[0] for d in con.description]
    print("Database size:")
    print(" | ".join(size_cols))
    for r in size_rows:
        print(" | ".join(str(x) for x in r))
    con.close()


if __name__ == "__main__":
    main()
