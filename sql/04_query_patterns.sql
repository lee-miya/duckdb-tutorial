-- 常用查询模式与 profiling

-- A. 等值（可走索引 / zone map）
EXPLAIN ANALYZE
SELECT line
FROM raw_lines
WHERE line = 'exact_value_here'
LIMIT 100;

-- B. 前缀
EXPLAIN ANALYZE
SELECT line
FROM raw_lines
WHERE line LIKE 'prefix%'
LIMIT 100;

-- C. 子串（预期全表扫描，10GB 级可能很慢）
EXPLAIN ANALYZE
SELECT count(*)
FROM raw_lines
WHERE contains(line, 'keyword');

-- D. 优先查 Parquet（谓词下推）
EXPLAIN ANALYZE
SELECT count(*)
FROM read_parquet('D:/duckdb_data/parquet/lines.parquet')
WHERE line = 'exact_value_here';

-- E. 抽样探查，避免首屏全表
SELECT * FROM raw_lines USING SAMPLE 0.1% (BERNOULLI);

-- F. 内存/临时占用概况
PRAGMA database_size;
SELECT * FROM duckdb_memory();
