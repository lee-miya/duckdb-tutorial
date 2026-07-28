"""
Build optional n-gram inverted index (disk-heavy; pilot with --limit-rows first).

  uv run python scripts/duckdb/07_build_ngram_index.py --limit-rows 100000
  uv run python scripts/duckdb/07_build_ngram_index.py --n 3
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
    parser = argparse.ArgumentParser(description="Build n-gram inverted postings")
    parser.add_argument("--db", default=str(DB_PATH))
    parser.add_argument("--table", default="raw_lines")
    parser.add_argument("--n", type=int, default=3)
    parser.add_argument("--limit-rows", type=int, default=0, help="0 = all rows")
    parser.add_argument(
        "--min-df",
        type=int,
        default=1,
        help="Drop grams with df < min-df (usually keep 1)",
    )
    parser.add_argument(
        "--max-df-ratio",
        type=float,
        default=0.5,
        help="Drop grams appearing in more than this fraction of rows (too common)",
    )
    args = parser.parse_args()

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
        raise SystemExit("Need id+line. Run 06_prepare_lines_with_id.py first.")

    src = args.table
    if args.limit_rows > 0:
        con.execute("DROP TABLE IF EXISTS ngram_src")
        con.execute(
            f"""
            CREATE TEMP TABLE ngram_src AS
            SELECT id, line FROM {args.table}
            ORDER BY id
            LIMIT {int(args.limit_rows)}
            """
        )
        src = "ngram_src"

    n_rows = con.execute(f"SELECT count(*) FROM {src}").fetchone()[0]
    max_df = max(1, int(n_rows * args.max_df_ratio))
    print(
        f"Building {args.n}-gram postings for {n_rows:,} rows "
        f"(max_df={max_df:,}). This can use a lot of temp disk."
    )

    t0 = time.perf_counter()
    con.execute("DROP TABLE IF EXISTS ngram_postings")
    con.execute("DROP TABLE IF EXISTS ngram_meta")

    # Expand grams → aggregate to list(id). Intermediate can be huge.
    con.execute(
        f"""
        CREATE TABLE ngram_postings AS
        WITH grams AS (
            SELECT
                r.id,
                hash(substring(r.line, g.i, {int(args.n)}))::UBIGINT AS gh
            FROM {src} r,
            LATERAL generate_series(
                1,
                greatest(length(r.line) - {int(args.n)} + 1, 0)
            ) AS g(i)
            WHERE length(r.line) >= {int(args.n)}
        ),
        agg AS (
            SELECT gh, list(id ORDER BY id) AS ids, count(*)::BIGINT AS df
            FROM grams
            GROUP BY gh
        )
        SELECT gh, ids, df
        FROM agg
        WHERE df >= {int(args.min_df)}
          AND df <= {int(max_df)}
        """
    )
    con.execute(
        """
        CREATE TABLE ngram_meta AS
        SELECT
            ?::VARCHAR AS source_table,
            ?::INTEGER AS n,
            ?::BIGINT AS source_rows,
            ?::BIGINT AS max_df
        """,
        [args.table, args.n, n_rows, max_df],
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_ngram_postings_gh ON ngram_postings (gh)")
    con.execute("CHECKPOINT")

    stats = con.execute(
        """
        SELECT count(*), sum(df), avg(len(ids)), max(len(ids))
        FROM ngram_postings
        """
    ).fetchone()
    print(
        f"Done in {time.perf_counter() - t0:.2f}s | "
        f"grams={stats[0]:,} sum_df={stats[1]:,} "
        f"avg_posting={stats[2]:.1f} max_posting={stats[3]}"
    )
    con.close()


if __name__ == "__main__":
    main()
