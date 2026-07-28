"""
End-to-end micro-benchmark for single-column TXT workflows.

1) Generates a sample TXT (optional)
2) Imports into DuckDB
3) Exports Parquet
4) Times count / equality / contains on table vs parquet

  python scripts/duckdb/05_benchmark.py --rows 2000000
  python scripts/duckdb/05_benchmark.py --input data/raw/data.txt --value some_existing_line
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    DB_PATH,
    PARQUET_FILE,
    RAW_DIR,
    apply_session_settings,
    ensure_dirs,
    sql_path,
)


def generate_sample(path: Path, rows: int) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    probe = None
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for i in range(rows):
            line = hashlib.sha1(f"row-{i}".encode()).hexdigest()
            if i == rows // 2:
                probe = line
            f.write(line + "\n")
    assert probe is not None
    return probe


def bench(con, label: str, sql: str) -> float:
    t0 = time.perf_counter()
    con.execute(sql).fetchall()
    dt = time.perf_counter() - t0
    print(f"  [{label:24s}] {dt:8.3f}s  |  {sql}")
    return dt


def main() -> None:
    parser = argparse.ArgumentParser(description="DuckDB single-column benchmark")
    parser.add_argument("--rows", type=int, default=1_000_000, help="Synthetic rows if no --input")
    parser.add_argument("--input", default="", help="Existing TXT path")
    parser.add_argument("--value", default="", help="Equality probe value")
    parser.add_argument("--keyword", default="abc", help="Substring keyword for contains()")
    parser.add_argument("--db", default=str(DB_PATH))
    args = parser.parse_args()

    ensure_dirs()
    if args.input:
        txt = Path(args.input).resolve()
        if not txt.is_file():
            raise SystemExit(f"Input not found: {txt}")
        probe = args.value
        if not probe:
            with txt.open("r", encoding="utf-8", errors="replace") as f:
                for i, line in enumerate(f):
                    if i >= 1000:
                        probe = line.rstrip("\n\r")
                        break
            if not probe:
                raise SystemExit("Could not pick probe value; pass --value")
    else:
        txt = RAW_DIR / f"sample_{args.rows}.txt"
        print(f"Generating {args.rows:,} rows -> {txt}")
        t_gen = time.perf_counter()
        probe = generate_sample(txt, args.rows)
        print(f"Generate {time.perf_counter() - t_gen:.2f}s, probe={probe}")

    db = Path(args.db)
    if db.exists():
        db.unlink()
    wal = Path(str(db) + ".wal")
    if wal.exists():
        wal.unlink()

    con = duckdb.connect(str(db))
    apply_session_settings(con)
    src = sql_path(txt)

    print("\n== Import ==")
    t0 = time.perf_counter()
    con.execute(
        f"""
        CREATE TABLE raw_lines AS
        SELECT line FROM read_csv(
            '{src}',
            header := false,
            columns := {{'line': 'VARCHAR'}},
            delim := ',',
            quote := '',
            escape := '',
            parallel := true,
            auto_detect := false
        )
        """
    )
    con.execute("CHECKPOINT")
    print(f"  import+checkpoint {time.perf_counter() - t0:.2f}s")
    n = con.execute("SELECT count(*) FROM raw_lines").fetchone()[0]
    print(f"  rows={n:,}")

    print("\n== Export Parquet ==")
    out = sql_path(PARQUET_FILE)
    if PARQUET_FILE.exists():
        PARQUET_FILE.unlink()
    t1 = time.perf_counter()
    con.execute(
        f"""
        COPY (SELECT line FROM raw_lines)
        TO '{out}'
        (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 122880)
        """
    )
    print(f"  parquet {time.perf_counter() - t1:.2f}s -> {out}")

    probe_sql = probe.replace("'", "''")
    kw = args.keyword.replace("'", "''")
    pq = out

    print("\n== Query timings ==")
    bench(con, "table count(*)", "SELECT count(*) FROM raw_lines")
    bench(con, "table equality", f"SELECT count(*) FROM raw_lines WHERE line = '{probe_sql}'")
    bench(con, "table contains", f"SELECT count(*) FROM raw_lines WHERE contains(line, '{kw}')")
    bench(con, "parquet count(*)", f"SELECT count(*) FROM read_parquet('{pq}')")
    bench(con, "parquet equality", f"SELECT count(*) FROM read_parquet('{pq}') WHERE line = '{probe_sql}'")
    bench(con, "parquet contains", f"SELECT count(*) FROM read_parquet('{pq}') WHERE contains(line, '{kw}')")

    print("\n== With ART index (equality) ==")
    t2 = time.perf_counter()
    con.execute("CREATE INDEX idx_raw_lines_line ON raw_lines (line)")
    print(f"  create index {time.perf_counter() - t2:.2f}s")
    bench(con, "indexed equality", f"SELECT count(*) FROM raw_lines WHERE line = '{probe_sql}'")

    print("\n== database_size ==")
    rows = con.execute("PRAGMA database_size").fetchall()
    cols = [d[0] for d in con.description]
    print(" | ".join(cols))
    for r in rows:
        print(" | ".join(str(x) for x in r))
    con.close()
    print("\nDone. If contains() dominates runtime, that is expected for substring search on VARCHAR.")


if __name__ == "__main__":
    main()
