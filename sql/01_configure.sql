-- DuckDB 会话基线配置（Windows Server 2022 + 9950X3D + 64GB）
-- 用法：duckdb lab.duckdb -c ".read sql/01_configure.sql"
-- 或在 Python 中逐条 execute。

-- 内存：约 75% RAM，给 OS 留余量
SET memory_limit = '48GB';

-- 物理核优先；导入阶段可临时改为 24
SET threads = 16;

-- 大文件导入/导出必备
SET preserve_insertion_order = false;

-- 将下面路径改成你的 NVMe 目录（正斜杠）
SET temp_directory = 'D:/duckdb_data/tmp';
SET max_temp_directory_size = '1500GB';

-- 查看生效配置
SELECT name, value
FROM duckdb_settings()
WHERE name IN (
    'memory_limit',
    'threads',
    'preserve_insertion_order',
    'temp_directory',
    'max_temp_directory_size',
    'max_memory'
)
ORDER BY name;
