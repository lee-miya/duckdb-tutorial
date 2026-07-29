-- 单列 TXT 导入模板（每行一个字段，无表头）
-- 推荐：read_csv（比 COPY 更适合脏数据：换行/超长行/编码/非严格模式）
-- 使用前修改路径。

SET preserve_insertion_order = false;

-- 非 UTF-8 源文件可选（许多编码需 encodings 扩展）：
-- INSTALL encodings; LOAD encodings;

CREATE OR REPLACE TABLE raw_lines AS
SELECT line
FROM read_csv(
    'D:/duckdb_data/raw/data.txt',
    -- 多文件：['D:/duckdb_data/raw/a.txt', 'D:/duckdb_data/raw/b.txt'],
    header := false,
    columns := {'line': 'VARCHAR'},
    delim := ',',              -- 行内不能出现；无逗号的 token/哈希用 ',' 即可
    quote := '',
    escape := '',
    parallel := true,
    auto_detect := false,
    strict_mode := false,      -- 脏 TXT 更稳；要强制结构校验再改 true
    -- ignore_errors := true,  -- 跳过坏行（导入后核对 count）
    -- encoding := 'gbk',      -- 或先用 scripts/duckdb/10_convert_to_utf8.py 转成 UTF-8
    max_line_size := 10485760  -- 单行最大 10MB，按实况调整
);

CHECKPOINT;

SELECT
    count(*) AS row_count,
    round(avg(length(line)), 2) AS avg_len,
    max(length(line)) AS max_len
FROM raw_lines;

-- 超大表请改用：
-- SELECT count(*), approx_count_distinct(line) FROM raw_lines;

-- ---------------------------------------------------------------------------
-- 备选：COPY（表已存在、文件很干净时可用；无 encoding / ignore_errors 等细项）
-- CREATE OR REPLACE TABLE raw_lines (line VARCHAR);
-- COPY raw_lines FROM 'D:/duckdb_data/raw/data.txt' (
--     HEADER false, DELIMITER ',', QUOTE '', ESCAPE '',
--     PARALLEL true, AUTO_DETECT false, MAX_LINE_SIZE 10485760
-- );
