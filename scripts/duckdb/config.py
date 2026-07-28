"""
Shared paths and DuckDB session defaults for this workstation profile.

Override via environment variables (no secrets required):
  DUCKDB_DATA_ROOT  default: <repo>/data
  DUCKDB_MEMORY     default: 48GB
  DUCKDB_THREADS    default: 16
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = Path(os.environ.get("DUCKDB_DATA_ROOT", REPO_ROOT / "data")).resolve()

RAW_DIR = DATA_ROOT / "raw"
PARQUET_DIR = DATA_ROOT / "parquet"
PARQUET_FILE = PARQUET_DIR / "lines.parquet"
TMP_DIR = DATA_ROOT / "tmp"
DB_PATH = DATA_ROOT / "lab.duckdb"

MEMORY_LIMIT = os.environ.get("DUCKDB_MEMORY", "48GB")
THREADS = int(os.environ.get("DUCKDB_THREADS", "16"))


def ensure_dirs() -> None:
    # Do not pre-create the parquet target path as an empty folder:
    # on Windows, COPY TO a directory path that already exists can fail.
    for p in (RAW_DIR, PARQUET_DIR, TMP_DIR):
        p.mkdir(parents=True, exist_ok=True)


def sql_path(p: Path) -> str:
    """DuckDB-friendly path with forward slashes."""
    return p.as_posix()


def apply_session_settings(conn) -> None:
    ensure_dirs()
    conn.execute(f"SET memory_limit = '{MEMORY_LIMIT}'")
    conn.execute(f"SET threads = {THREADS}")
    conn.execute("SET preserve_insertion_order = false")
    conn.execute(f"SET temp_directory = '{sql_path(TMP_DIR)}'")
    conn.execute("SET max_temp_directory_size = '1500GB'")
