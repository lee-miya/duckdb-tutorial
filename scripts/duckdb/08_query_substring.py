"""
Substring query runner: scan / bloom / ngram modes.

Bloom path: Python prefilter on BLOB signatures, then DuckDB contains verify.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bloom_ngram import bloom_blob_may_contain, iter_ngrams
from config import DB_PATH, apply_session_settings


def esc(s: str) -> str:
    return s.replace("'", "''")


def timed_fetch(con, sql: str, explain: bool):
    if explain:
        for row in con.execute(f"EXPLAIN ANALYZE {sql}").fetchall():
            print(row[0] if len(row) == 1 else row)
    t0 = time.perf_counter()
    rows = con.execute(sql).fetchall()
    return rows, time.perf_counter() - t0


def bloom_candidate_ids(con, table: str, kw: str, n: int, m_bits: int, k: int) -> list[int]:
    bloom_table = f"{table}_bloom"
    rows = con.execute(f"SELECT id, sig FROM {bloom_table}").fetchall()
    out = []
    for rid, sig in rows:
        if sig is None:
            continue
        if bloom_blob_may_contain(bytes(sig), kw, n=n, m_bits=m_bits, k=k):
            out.append(int(rid))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Substring fuzzy query")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--table", default="raw_lines")
    parser.add_argument("--keyword", required=True)
    parser.add_argument(
        "--mode",
        choices=["scan", "like", "bloom", "ngram", "count-scan", "count-bloom", "count-ngram"],
        default="count-scan",
    )
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--explain", action="store_true")
    parser.add_argument("--case-insensitive", action="store_true")
    args = parser.parse_args()

    kw = args.keyword.lower() if args.case_insensitive else args.keyword
    kw_sql = esc(kw)
    line_col = "lower(r.line)" if args.case_insensitive else "r.line"

    con = duckdb.connect(str(Path(args.db)), read_only=True)
    apply_session_settings(con)

    t_all = time.perf_counter()
    mode = args.mode

    if mode in ("bloom", "count-bloom"):
        meta = con.execute("SELECT n, m_bits, k FROM bloom_meta LIMIT 1").fetchone()
        if not meta:
            raise SystemExit("bloom_meta missing. Run 07_build_bloom_filter.py first.")
        n, m_bits, k = int(meta[0]), int(meta[1]), int(meta[2])
        t0 = time.perf_counter()
        ids = bloom_candidate_ids(con, args.table, kw, n, m_bits, k)
        print(f"bloom candidates={len(ids):,} filter_time={time.perf_counter() - t0:.3f}s")
        if not ids:
            print("time=0.000s result=[(0,)]" if mode.startswith("count") else "time=0.000s result=[]")
            con.close()
            return
        # Chunk IN lists to avoid oversized SQL
        chunk = 20000
        total = 0
        samples: list = []
        t1 = time.perf_counter()
        for i in range(0, len(ids), chunk):
            part = ids[i : i + chunk]
            id_list = ", ".join(str(x) for x in part)
            if mode == "count-bloom":
                total += con.execute(
                    f"""
                    SELECT count(*) FROM {args.table} r
                    WHERE r.id IN ({id_list})
                      AND length({line_col}) >= {len(kw)}
                      AND contains({line_col}, '{kw_sql}')
                    """
                ).fetchone()[0]
            else:
                rows = con.execute(
                    f"""
                    SELECT r.id, r.line FROM {args.table} r
                    WHERE r.id IN ({id_list})
                      AND length({line_col}) >= {len(kw)}
                      AND contains({line_col}, '{kw_sql}')
                    LIMIT {int(args.limit)}
                    """
                ).fetchall()
                samples.extend(rows)
                if len(samples) >= args.limit:
                    samples = samples[: args.limit]
                    break
        dt = time.perf_counter() - t1
        if mode == "count-bloom":
            print(f"verify_time={dt:.3f}s total_time={time.perf_counter() - t_all:.3f}s result=[({total},)]")
        else:
            print(f"verify_time={dt:.3f}s total_time={time.perf_counter() - t_all:.3f}s result={samples[:3]}")
        con.close()
        return

    if mode == "scan":
        sql = f"""
            SELECT r.id, r.line FROM {args.table} r
            WHERE length({line_col}) >= {len(kw)}
              AND contains({line_col}, '{kw_sql}')
            LIMIT {int(args.limit)}
        """
    elif mode == "count-scan":
        sql = f"""
            SELECT count(*) FROM {args.table} r
            WHERE length({line_col}) >= {len(kw)}
              AND contains({line_col}, '{kw_sql}')
        """
    elif mode == "like":
        sql = f"""
            SELECT count(*) FROM {args.table} r
            WHERE {line_col} LIKE '%{kw_sql}%'
        """
    elif mode in ("ngram", "count-ngram"):
        meta = con.execute("SELECT n FROM ngram_meta LIMIT 1").fetchone()
        if not meta:
            raise SystemExit("ngram_meta missing. Run 07_build_ngram_index.py first.")
        n = int(meta[0])
        grams = iter_ngrams(kw, n)
        if not grams:
            raise SystemExit(f"keyword shorter than n={n}; use scan mode")
        gram_list = ", ".join(f"'{esc(g)}'" for g in grams)
        hashes = [
            r[0]
            for r in con.execute(
                f"SELECT hash(x)::UBIGINT FROM (SELECT unnest([{gram_list}]) AS x)"
            ).fetchall()
        ]
        hash_list = ", ".join(str(h) for h in hashes)
        ranked = con.execute(
            f"""
            SELECT gh, df FROM ngram_postings
            WHERE gh IN ({hash_list})
            ORDER BY df ASC
            """
        ).fetchall()
        if not ranked:
            print("No grams in index; use count-scan")
            sql = f"""
                SELECT count(*) FROM {args.table} r
                WHERE length({line_col}) >= {len(kw)}
                  AND contains({line_col}, '{kw_sql}')
            """
        else:
            use = ranked[: min(3, len(ranked))]
            print("Using rarest gram dfs:", [int(r[1]) for r in use])
            inter = " INTERSECT ".join(
                f"(SELECT unnest(ids) AS id FROM ngram_postings WHERE gh = {gh})"
                for gh, _df in use
            )
            if mode == "count-ngram":
                sql = f"""
                    SELECT count(*) FROM {args.table} r
                    WHERE r.id IN ({inter})
                      AND length({line_col}) >= {len(kw)}
                      AND contains({line_col}, '{kw_sql}')
                """
            else:
                sql = f"""
                    SELECT r.id, r.line FROM {args.table} r
                    WHERE r.id IN ({inter})
                      AND length({line_col}) >= {len(kw)}
                      AND contains({line_col}, '{kw_sql}')
                    LIMIT {int(args.limit)}
                """
    else:
        raise SystemExit(f"unknown mode: {mode}")

    print(f"mode={mode} keyword_len={len(kw)}")
    rows, dt = timed_fetch(con, sql, args.explain)
    print(f"time={dt:.3f}s result={rows[:3] if rows else rows}")
    con.close()


if __name__ == "__main__":
    main()
