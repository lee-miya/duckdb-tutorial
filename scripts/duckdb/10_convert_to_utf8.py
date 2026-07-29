"""
Stream-convert a huge text file to UTF-8 without loading it into RAM.

PowerShell Get-Content / Set-Content often OOM on tens of GB; this script
reads/writes in bounded chunks (default 8 MiB of decoded text).

Examples:
  # GBK / GB18030 (common on Chinese Windows exports)
  uv run python scripts/duckdb/10_convert_to_utf8.py `
    --input D:/duckdb_data/raw/big.txt --from gbk `
    --output D:/duckdb_data/raw/big.utf8.txt

  # Probe first 64 KiB (heuristic)
  uv run python scripts/duckdb/10_convert_to_utf8.py --input D:/raw/a.txt --detect

Alternative (no pre-convert): DuckDB read_csv(..., encoding := 'gbk') — see docs.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path


COMMON_CODECS = (
    "utf-8",
    "utf-8-sig",
    "gb18030",
    "gbk",
    "cp936",
    "latin-1",
    "cp1252",
)


def detect_codec(path: Path, sample_bytes: int = 65536) -> None:
    raw = path.read_bytes()[:sample_bytes]
    print(f"file={path} sample={len(raw):,} bytes")
    if raw.startswith(b"\xef\xbb\xbf"):
        print("hint: UTF-8 BOM → --from utf-8-sig")
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        print("hint: UTF-16 BOM → --from utf-16")
    for codec in COMMON_CODECS:
        try:
            text = raw.decode(codec)
            bad = text.count("\ufffd")
            printable = sum(1 for c in text if c.isprintable() or c in "\r\n\t")
            ratio = printable / max(1, len(text))
            print(f"  {codec:12} ok  replacement={bad} printable_ratio={ratio:.3f}")
        except UnicodeDecodeError as e:
            print(f"  {codec:12} fail {e}")


def convert(
    src: Path,
    dst: Path,
    from_codec: str,
    *,
    errors: str,
    chunk_chars: int,
    overwrite: bool,
) -> None:
    if not src.is_file():
        raise FileNotFoundError(src)
    if dst.resolve() == src.resolve():
        raise SystemExit("--output must differ from --input (in-place not supported)")
    if dst.exists() and not overwrite:
        raise SystemExit(f"Refusing to overwrite existing file: {dst} (pass --overwrite)")

    dst.parent.mkdir(parents=True, exist_ok=True)
    total_in = src.stat().st_size
    bytes_in = 0
    lines = 0
    t0 = time.perf_counter()
    last_report = t0

    # TextIOWrapper + bounded read: constant memory, correct multi-byte boundaries.
    with (
        src.open("r", encoding=from_codec, errors=errors, newline="") as fin,
        dst.open("w", encoding="utf-8", newline="\n", errors=errors) as fout,
    ):
        while True:
            chunk = fin.read(chunk_chars)
            if not chunk:
                break
            # Approximate progress from underlying buffer position when available
            try:
                bytes_in = fin.buffer.tell()
            except Exception:
                bytes_in = min(total_in, bytes_in + len(chunk.encode("utf-8", errors="replace")))

            text = chunk.replace("\r\n", "\n").replace("\r", "\n")
            fout.write(text)
            lines += text.count("\n")

            now = time.perf_counter()
            if now - last_report >= 2.0:
                pct = 100.0 * bytes_in / max(1, total_in)
                mb_s = (bytes_in / (1024 * 1024)) / max(1e-6, now - t0)
                print(
                    f"  {pct:5.1f}%  {bytes_in / 1e9:.2f}/{total_in / 1e9:.2f} GB  "
                    f"{mb_s:.1f} MiB/s  lines~{lines:,}"
                )
                last_report = now

    elapsed = time.perf_counter() - t0
    out_size = dst.stat().st_size
    print(
        f"done in {elapsed:.1f}s | in={total_in / 1e9:.2f}GB out={out_size / 1e9:.2f}GB "
        f"| ~lines={lines:,} | {from_codec} → utf-8 | {dst}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Stream-convert text file to UTF-8")
    parser.add_argument("--input", required=True, help="Source file path")
    parser.add_argument("--output", help="Destination UTF-8 path")
    parser.add_argument(
        "--from",
        dest="from_codec",
        default="gb18030",
        help="Source encoding (default: gb18030). Common: gbk, utf-8, utf-8-sig, cp1252",
    )
    parser.add_argument(
        "--errors",
        default="strict",
        choices=("strict", "replace", "ignore"),
        help="Decode error policy (default: strict)",
    )
    parser.add_argument(
        "--chunk-mb",
        type=float,
        default=8.0,
        help="Approx decoded chunk size in MiB (default: 8)",
    )
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument(
        "--detect",
        action="store_true",
        help="Only probe likely codecs on a small sample; do not convert",
    )
    args = parser.parse_args()

    src = Path(args.input)
    if args.detect:
        detect_codec(src)
        return
    if not args.output:
        raise SystemExit("--output is required unless --detect")

    # ~1 byte/char for ASCII-heavy; use char count ≈ chunk MiB for bound
    chunk_chars = max(4096, int(args.chunk_mb * 1024 * 1024))
    convert(
        src,
        Path(args.output),
        args.from_codec,
        errors=args.errors,
        chunk_chars=chunk_chars,
        overwrite=args.overwrite,
    )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        raise SystemExit(130) from None
