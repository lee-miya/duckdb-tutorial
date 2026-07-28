-- 单列 TXT 导入模板（每行一个字段，无表头）
-- 使用前修改路径。

SET preserve_insertion_order = false;

CREATE SCHEMA IF NOT EXISTS main;

CREATE OR REPLACE TABLE raw_lines (
    line VARCHAR
);

-- 整行作为一列：行内不能出现 DELIMITER 字符。
-- 无逗号的哈希/Token 文本用 ',' 即可；若值含逗号，改成极少出现的字符（如 Unit Separator）。
COPY raw_lines FROM 'D:/duckdb_data/raw/data.txt' (
    HEADER false,
    DELIMITER ',',
    QUOTE '',
    ESCAPE '',
    PARALLEL true,
    AUTO_DETECT false,
    MAX_LINE_SIZE 10485760
);

CHECKPOINT;

SELECT
    count(*) AS row_count,
    round(avg(length(line)), 2) AS avg_len,
    max(length(line)) AS max_len,
    count(DISTINCT line) AS approx_note_use_approx_for_huge
FROM raw_lines;

-- 超大表请改用：
-- SELECT count(*), approx_count_distinct(line) FROM raw_lines;
