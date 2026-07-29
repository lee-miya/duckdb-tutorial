-- 存储优化：导出 Parquet +（可选）等值索引

SET preserve_insertion_order = false;

-- 1) 导出 ZSTD Parquet（主查询面）
-- 单文件：
COPY (
    SELECT line FROM raw_lines
) TO 'D:/duckdb_data/parquet/lines.parquet'
    (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 122880);

-- 多文件（并行写出；模糊查询仍须扫全量，见子串专题）：
-- COPY (SELECT line FROM raw_lines)
-- TO 'D:/duckdb_data/parquet/lines_parts'
-- (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 122880, PER_THREAD_OUTPUT true);

-- 2) 仅当高频等值/规范化等值查询时建索引（会增大体积、拖慢后续写入）
-- CREATE INDEX IF NOT EXISTS idx_raw_lines_line ON raw_lines (line);
-- CREATE INDEX IF NOT EXISTS idx_raw_lines_lower ON raw_lines (lower(line));

CHECKPOINT;

-- 3) 对比直查 Parquet
SELECT count(*) AS n
FROM read_parquet('D:/duckdb_data/parquet/lines.parquet');
