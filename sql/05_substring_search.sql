-- 子串模糊匹配模板（LIKE '%kw%'）
-- ART 索引对此无效；优先 contains + 长度预过滤 + LIMIT/count

SET preserve_insertion_order = false;

-- A. 计数（推荐先跑这个评估耗时）
SELECT count(*) AS hit_count
FROM raw_lines
WHERE length(line) >= length('keyword')
  AND contains(line, 'keyword');

-- B. 样例行
SELECT id, line
FROM raw_lines
WHERE length(line) >= length('keyword')
  AND contains(line, 'keyword')
LIMIT 100;

-- C. 对比 LIKE（语义接近，一般不比 contains 更快）
SELECT count(*)
FROM raw_lines
WHERE line LIKE '%' || 'keyword' || '%';

-- D. Profiling
EXPLAIN ANALYZE
SELECT count(*)
FROM raw_lines
WHERE length(line) >= length('keyword')
  AND contains(line, 'keyword');
