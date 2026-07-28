"""
Benchmark LIKE / contains on variable-length lines (optional Bloom).

  uv run python scripts/duckdb/09_benchmark_substring.py --rows 100000
  uv run python scripts/duckdb/09_benchmark_substring.py --rows 20000 --with-bloom
"""

from __future__ import annotations

import argparse
import hashlib
import random
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bloom_ngram import bloom_blob_may_contain, bloom_from_text
from config import DB_PATH, RAW_DIR, apply_session_settings, ensure_dirs


def make_line(rng: random.Random, i: int) -> str:
    roll = rng.random()
    if roll < 0.55:
        n = rng.randint(80, 480)
    elif roll < 0.85:
        n = rng.randint(500, 999)
    else:
        n = rng.randint(1000, 2000)
    base = hashlib.sha1(f"L{i}".encode()).hexdigest()
    body = (base * ((n // len(base)) + 1))[:n]
    if i % 17 == 0:
        pos = rng.randint(0, max(0, n - 8))
        body = (body[:pos] + "abc12xyz" + body[pos + 8 :])[:n]
    return body


def bench(con, label: str, sql: str) -> float:
    t0 = time.perf_counter()
    con.execute(sql).fetchall()
    dt = time.perf_counter() - t0
    print(f"  [{label:22s}] {dt:8.3f}s")
    return dt


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark substring strategies")
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--keyword", default="abc12")
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--with-bloom", action="store_true")
    parser.add_argument("--m-bits", type=int, default=1024)
    parser.add_argument("--batch-size", type=int, default=20000)
    args = parser.parse_args()

    ensure_dirs()
    db = Path(args.db)
    kw = args.keyword
    kw_sql = kw.replace("'", "''")

    if not args.skip_build:
        if db.exists():
            db.unlink()
        wal = Path(str(db) + ".wal")
        if wal.exists():
            wal.unlink()

        con = duckdb.connect(str(db))
        apply_session_settings(con)
        print(f"Generating {args.rows:,} variable-length lines...")
        t0 = time.perf_counter()
        txt = RAW_DIR / f"substr_bench_{args.rows}.txt"
        rng = random.Random(42)
        with txt.open("w", encoding="utf-8", newline="\n") as f:
            for i in range(args.rows):
                f.write(make_line(rng, i) + "\n")
        print(f"  write txt {time.perf_counter() - t0:.2f}s -> {txt}")

        t1 = time.perf_counter()
        con.execute(
            f"""
            CREATE TABLE raw_lines AS
            SELECT row_number() OVER ()::BIGINT AS id, line
            FROM read_csv(
                '{txt.as_posix()}',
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
        print(f"  import {time.perf_counter() - t1:.2f}s")

        if args.with_bloom:
            con.execute("DROP TABLE IF EXISTS raw_lines_bloom")
            con.execute("DROP TABLE IF EXISTS bloom_meta")
            con.execute("CREATE TABLE raw_lines_bloom (id BIGINT, sig BLOB)")
            con.execute(
                """
                CREATE TABLE bloom_meta (
                    source_table VARCHAR, n INTEGER, m_bits INTEGER, k INTEGER, limbs INTEGER
                )
                """
            )
            limbs_n = args.m_bits // 64
            con.execute(
                "INSERT INTO bloom_meta VALUES ('raw_lines', 3, ?, 3, ?)",
                [args.m_bits, limbs_n],
            )
            print("Building Bloom (BLOB)...")
            t2 = time.perf_counter()
            min_id, max_id = con.execute("SELECT min(id), max(id) FROM raw_lines").fetchone()
            start = min_id
            done = 0
            while start <= max_id:
                end = start + args.batch_size - 1
                rows = con.execute(
                    "SELECT id, line FROM raw_lines WHERE id BETWEEN ? AND ?",
                    [start, end],
                ).fetchall()
                if rows:
                    payload = [
                        (int(rid), bloom_from_text(str(line or ""), n=3, m_bits=args.m_bits, k=3))
                        for rid, line in rows
                    ]
                    con.executemany("INSERT INTO raw_lines_bloom VALUES (?, ?)", payload)
                    done += len(rows)
                    print(f"  bloom rows {done:,}")
                start = end + 1
            con.execute("CHECKPOINT")
            print(f"  bloom {time.perf_counter() - t2:.2f}s ({done:,} rows)")
    else:
        con = duckdb.connect(str(db))
        apply_session_settings(con)

    print(f"\n== Query keyword={kw!r} ==")
    bench(con, "LIKE %kw%", f"SELECT count(*) FROM raw_lines r WHERE r.line LIKE '%{kw_sql}%'")
    bench(con, "contains", f"SELECT count(*) FROM raw_lines r WHERE contains(r.line, '{kw_sql}')")
    bench(
        con,
        "len+contains",
        f"""
        SELECT count(*) FROM raw_lines r
        WHERE length(r.line) >= {len(kw)} AND contains(r.line, '{kw_sql}')
        """,
    )

    if args.with_bloom or args.skip_build:
        meta = con.execute("SELECT n, m_bits, k FROM bloom_meta LIMIT 1").fetchone()
        if meta:
            n, m_bits, k = int(meta[0]), int(meta[1]), int(meta[2])
            t0 = time.perf_counter()
            rows = con.execute("SELECT id, sig FROM raw_lines_bloom").fetchall()
            ids = [
                int(rid)
                for rid, sig in rows
                if sig is not None
                and bloom_blob_may_contain(bytes(sig), kw, n=n, m_bits=m_bits, k=k)
            ]
            print(f"  [{'bloom filter':22s}] {time.perf_counter() - t0:8.3f}s  candidates={len(ids):,}")
            if ids:
                # verify in chunks
                t1 = time.perf_counter()
                total = 0
                chunk = 20000
                for i in range(0, len(ids), chunk):
                    id_list = ", ".join(str(x) for x in ids[i : i + chunk])
                    total += con.execute(
                        f"""
                        SELECT count(*) FROM raw_lines r
                        WHERE r.id IN ({id_list})
                          AND contains(r.line, '{kw_sql}')
                        """
                    ).fetchone()[0]
                print(f"  [{'bloom+contains':22s}] {time.perf_counter() - t1:8.3f}s  hits={total}")
        elif args.with_bloom:
            print("  bloom meta missing")

    con.close()
    print("\nDone.")


if __name__ == "__main__":
    main()
