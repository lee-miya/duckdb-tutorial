# DuckDB 容量评估与性能优化指南

适用环境（本文默认配置）：

| 项目 | 规格 |
|------|------|
| OS | Windows Server 2022 |
| CPU | AMD Ryzen 9 9950X3D（16 核 / 32 线程） |
| 内存 | 64 GB |
| 磁盘 | 4 TB NVMe SSD |
| 数据形态 | 单列多行 TXT（每行一个字段） |
| 痛点 | 约 10 GB 入库后查询很慢 |

文档配套脚本：`scripts/duckdb/`、`sql/`。

---

## 1. 结论：你这台机器能查多大？

DuckDB **没有**像「最大库容量 = X GB」这类硬上限；本地 NVMe 上原生 `.duckdb` 文件可到 TB 级。真正限制的是：**内存、临时盘、查询形态、存储格式**。

### 1.1 按场景估算（64 GB 内存 + 4 TB NVMe）

| 场景 | 建议上限（经验值） | 说明 |
|------|-------------------|------|
| A. 全量热数据常驻缓冲，交互式分析 | **压缩后约 20–40 GB**（原始文本常约 40–80 GB） | `memory_limit` 建议 48 GB（约 75% RAM），留 OS 与其它进程 |
| B. Out-of-core（溢出到磁盘）选择性查询 | **100 GB – 1 TB+** | 靠 `temp_directory` 落在 NVMe；全表扫描会变慢但仍可跑完 |
| C. 磁盘绝对上限 | **约 3 TB 可用空间** | 留出库文件 + `.tmp` 溢出 + Parquet 副本 |
| D. 单列 VARCHAR 全文 `LIKE '%x%'` | **即使 10 GB 也会慢** | 无法用索引；本质是全表字符串扫描 |

**对你现在的 10 GB：** 容量完全够。慢几乎一定是 **格式/导入方式/查询写法**，不是「机器扛不住」。

### 1.2 为什么「单列 TXT → 10G」特别容易慢？

1. **VARCHAR 压缩差**：高基数、长随机字符串时，持久化压缩收益有限，扫描带宽接近「解压后的有效字符串体积」。
2. **默认按行组并行**：行组默认约 **122,880** 行；若总行数不够大，线程吃不饱（9950X3D 有 16 物理核）。
3. **`LIKE '%keyword%'` / `contains`**：无法走 ART 索引，必须读完整列。
4. **错误导入**：逐行 `INSERT`、未关 `preserve_insertion_order`、用内存库却期望压缩、未 `CHECKPOINT`。
5. **Windows 上线程过多**：逻辑线程 32 有时不如 `threads=16`（物理核）稳。

### 1.3 容量公式（便于自估）

```text
舒适交互体积 ≈ memory_limit × 压缩比 × 0.5～0.7
  （0.5～0.7 留给哈希表、排序、窗口等中间结果）

可完成但不一定快的体积 ≈ NVMe 可用空间 × 0.3～0.5
  （同时要放 .duckdb + temp spill + 可能的 parquet 副本）
```

单列英文/哈希类文本压缩比常约 **1.2～2.5×**；数字/枚举类可达 **5～20×**。请用本文 `05_benchmark.py` 实测你的数据。

---

## 2. 数据库设置优化（9950X3D + 64G）

推荐基线（写入持久库后每次会话执行，或放进启动脚本）：

```sql
-- 内存：留约 16GB 给 OS / 杀毒 / 其它服务
SET memory_limit = '48GB';

-- 9950X3D：优先物理核；若 EXPLAIN ANALYZE 显示 CPU 吃不满可试 24～28
SET threads = 16;

-- 大文件导入/导出必须关，否则易 OOM 或变慢
SET preserve_insertion_order = false;

-- 临时溢出目录：务必放在同一块高速 NVMe，路径用正斜杠或转义
SET temp_directory = 'D:/duckdb_tmp';
SET max_temp_directory_size = '1500GB';

-- 可选：关闭对象缓存以外的实验项按版本而定
-- SET enable_object_cache = true;  -- 视版本可用性
```

### 2.1 参数说明

| 参数 | 建议值 | 原因 |
|------|--------|------|
| `memory_limit` / `max_memory` | `48GB` | 默认约 80% RAM；服务器上建议显式留余量，避免 Windows 分页抖动 |
| `threads` | `16`（可调 12–24） | 超线程有时增加争用；导入可短时提到 24 |
| `preserve_insertion_order` | `false` | 官方大文件导入关键建议；不需要行序时务必关 |
| `temp_directory` | NVMe 专用目录 | Out-of-core 的生命线；不要放系统盘若系统盘较慢 |
| `max_temp_directory_size` | `500GB`～`1500GB` | 防止 spill 写满整盘 |
| 持久化 vs 内存库 | **优先持久化 `.duckdb`** | 磁盘表才默认启用轻量压缩；内存表反而可能更慢更大 |

### 2.2 创建/挂载数据库

```sql
-- 新建持久库（推荐）
ATTACH 'D:/data/lab.duckdb' AS lab (READ_WRITE);
USE lab;

-- 若小表极多、需要更细并行，可调小行组（权衡元数据与压缩）
-- ATTACH 'D:/data/lab.duckdb' AS lab (ROW_GROUP_SIZE 65536);
```

### 2.3 Windows Server 额外注意

- 把数据库目录、`temp_directory`、源 TXT、导出 Parquet **都放在同一 NVMe**。
- 排除杀毒实时扫描对 `*.duckdb`、`*.wal`、临时目录的拦截（否则导入/查询会莫名变慢）。
- 使用 **NTFS**；保证电源计划为「高性能」。
- 路径在 SQL 中推荐 `D:/path/file.txt`（正斜杠），避免反斜杠转义问题。

完整 SQL 见：`sql/01_configure.sql`。

---

## 3. 数据导入优化（单列多行 TXT）

### 3.1 目标格式

推荐流水线：

```text
单列 TXT  →  (可选：流式转 UTF-8)  →  (可选切分为多文件)
         →  DuckDB read_csv / CTAS
         →  CHECKPOINT
         →  导出 ZSTD Parquet（查询主路径）
         →  需要时再建 ART 索引（等值/前缀）
```

**为什么优先 Parquet？**

- 列存 + 压缩 + 谓词/投影下推；过滤查询可少读大量数据。
- 单列场景下，把「分析库」做成 **Parquet 湖 + DuckDB 直查** 往往比单一巨型 `.duckdb` 更灵活。

### 3.2 `read_csv` vs `COPY`：该用哪个？

| 能力 | `read_csv` / CTAS | `COPY ... FROM` |
|------|-------------------|-----------------|
| 显式列类型、跳过 sniff | ✅ `columns={...}` | 有限 |
| `encoding=`（GBK 等） | ✅（常需 `INSTALL encodings`） | ❌ 文档标明 encoding 仅 read_csv |
| `ignore_errors` / rejects | ✅ | 部分版本支持较弱 |
| `strict_mode` | ✅ | 有对应选项但排错不如函数灵活 |
| `max_line_size` | ✅ | ✅ |
| 多文件列表一次导入 | ✅ | 需多次或 glob 视版本 |
| 极干净、表已建好的追加 | 可用 | ✅ 很合适 |

**结论（与你现场实践一致）：单列脏 TXT（换行异常、超长行、非严格 CSV）优先 `read_csv`。**  
仓库脚本 `02_import_single_column_txt.py` 与 `sql/02_import_txt.sql` 已默认走这条路径。`COPY` 仅作干净文件的备选。

脏数据常用开关：

```sql
FROM read_csv(
  'D:/data/raw/data.txt',
  header := false,
  columns := {'line': 'VARCHAR'},
  delim := ',',
  quote := '',
  escape := '',
  parallel := true,
  auto_detect := false,
  strict_mode := false,
  -- ignore_errors := true,   -- 跳过坏行；导入后务必核对 count
  max_line_size := 10485760
);
```

### 3.3 正确导入（批量，禁止逐行 INSERT）

假设文件每行一个值、无表头、UTF-8：

```sql
SET preserve_insertion_order = false;

CREATE OR REPLACE TABLE raw_lines AS
SELECT line
FROM read_csv(
    'D:/data/raw/data.txt',
    header := false,
    columns := {'line': 'VARCHAR'},
    delim := ',',           -- 行内不能出现该字符；无逗号的 token/哈希用 ',' 即可
    quote := '',
    escape := '',
    parallel := true,
    auto_detect := false,
    strict_mode := false,
    max_line_size := 10485760
);
```

若字段本身含逗号，把 `delim` 换成数据中不存在的字符（例如 Unit Separator `\x1F`），或先用 `scripts/duckdb/split_txt.py` 切分后再导入。

导入后立刻：

```sql
CHECKPOINT;
SELECT count(*) AS n, avg(length(line)) AS avg_len, max(length(line)) AS max_len
FROM raw_lines;
```

### 3.4 大文件编码：UTF-8 与「内存不够」

DuckDB 对 **UTF-8** 最顺；GBK/GB18030 等可以：

1. **推荐：导入前流式转 UTF-8**（恒定内存，可处理几十 GB）  
2. **或：不转码，用 `read_csv(..., encoding := 'gbk')`**（需 encodings 扩展；脏文件仍可能踩坑）

**不要**用 PowerShell 整文件 `Get-Content | Set-Content`：会把整文件读进内存，几十 GB 必 OOM。

```powershell
# 1) 先探测可能编码
uv run python scripts\duckdb\10_convert_to_utf8.py --input D:\duckdb_data\raw\big.txt --detect

# 2) 流式转 UTF-8（默认按 gb18030 读；可改 --from gbk）
uv run python scripts\duckdb\10_convert_to_utf8.py `
  --input  D:\duckdb_data\raw\big.txt `
  --from   gb18030 `
  --output D:\duckdb_data\raw\big.utf8.txt

# 备选：.NET 流式（系统 ANSI / GBK）
.\scripts\duckdb\Convert-ToUtf8.ps1 `
  -InputPath  D:\duckdb_data\raw\big.txt `
  -OutputPath D:\duckdb_data\raw\big.utf8.txt `
  -FromEncoding Default
```

磁盘要预留约 **源文件同等大小** 的输出空间；可先 `--detect`，再转码，最后删源文件或只保留 UTF-8。

### 3.5 大文件并行小技巧

| 技巧 | 做法 |
|------|------|
| 切分源文件 | `split_txt.py` 切成 8～16 个约 0.5～2 GB 的 TXT，再用 `read_csv([..])` 一次导入 |
| 跳过类型推断 | `columns={...}` + `auto_detect=false` |
| 关插入顺序 | `preserve_insertion_order=false` |
| 压缩源文件 | 多个 `.gz` 往往比单个巨大未压缩文件更吃满 CPU |
| 勿用 Python 逐行 insert | 用 `read_csv` / `COPY` / `CREATE TABLE AS` |

### 3.6 导入后转为 Parquet（强烈推荐）

```sql
COPY (
    SELECT line FROM raw_lines
) TO 'D:/data/parquet/lines.parquet'
    (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 122880);

-- 之后查询可以直接：
-- SELECT count(*) FROM 'D:/data/parquet/lines.parquet' WHERE line = 'exact';
```

多文件目录（便于并行与增量）：

```sql
COPY (SELECT line FROM raw_lines)
TO 'D:/data/parquet/lines_parts'
(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 122880, PER_THREAD_OUTPUT true);

-- 查询：
-- SELECT count(*) FROM read_parquet('D:/data/parquet/lines_parts/*.parquet')
-- WHERE contains(line, 'keyword');
```

Python 一键导入见：`scripts/duckdb/02_import_single_column_txt.py`。

---

## 4. 查询优化

### 4.1 先分清查询类型

| 查询类型 | 示例 | 优化 |
|----------|------|------|
| 等值 | `WHERE line = 'abc'` | `CREATE INDEX ... ON (line)` 或哈希分桶列 |
| 前缀 | `WHERE line LIKE 'abc%'` | ART 索引可能有帮助；或存 `prefix` 列 |
| 子串 | `WHERE line LIKE '%abc%'` / `contains(line,'abc')` | **ART 无效**。见专题文档与 Bloom/N-gram 脚本 |
| 聚合 | `count(*)` / `approx_count_distinct` | 持久表/Parquet；避免 `SELECT *` |
| 抽样探查 | `USING SAMPLE 1%` | 先 SAMPLE 再全量 |

> **已确认业务形态为 `LIKE '%x%'`、行长约 &lt;500～2000：**  
> 请直接阅读 [duckdb-substring-like-optimization.md](duckdb-substring-like-optimization.md)，并用 `08_query_substring.py` / `09_benchmark_substring.py`。

### 4.2 推荐索引（仅对等值/前缀）

```sql
-- 注意：索引会增大库体积、拖慢导入；仅在等值查找频繁时建
CREATE INDEX IF NOT EXISTS idx_raw_lines_line ON raw_lines (line);

-- 表达式索引示例：规范化后再查
CREATE INDEX IF NOT EXISTS idx_raw_lines_lower ON raw_lines (lower(line));
-- SELECT * FROM raw_lines WHERE lower(line) = lower(?);
```

### 4.3 查询写法清单

```sql
-- 好：只要需要的列
SELECT line FROM raw_lines WHERE line = ? LIMIT 100;

-- 差：把结果拽进 Python 再过滤
SELECT * FROM raw_lines;  -- 然后在客户端循环

-- 好：先限制再加工
SELECT line FROM raw_lines WHERE line LIKE 'prefix%' LIMIT 1000;

-- 探活：不要每次全表 count 当 health
SELECT 1;

-- 分析计划
EXPLAIN SELECT count(*) FROM raw_lines WHERE contains(line, 'kw');
EXPLAIN ANALYZE SELECT count(*) FROM raw_lines WHERE line = 'exact_value';
```

### 4.4 连接与会话

- **复用同一个连接**；不要每条 SQL 开关库（会丢缓存）。
- 短查询极多时用 Prepared Statement；长 OLAP 查询直接执行即可。
- DuckDB 更适合「少而重」的分析查询，而不是高并发小事务。

### 4.5 针对「10G 已经很慢」的排查顺序

1. `EXPLAIN ANALYZE` 看是否全表扫描、是否落盘 spill（`temporary_storage`）。
2. 确认用的是 **持久库或 Parquet**，不是未压缩的内存大表。
3. 若是 `LIKE '%x%'`：按 [子串专题](duckdb-substring-like-optimization.md) 做 contains 调优 → Bloom →（可选）倒排/外部引擎。
4. 检查 `threads`、杀毒、磁盘是否在 NVMe。
5. 运行 `scripts/duckdb/09_benchmark_substring.py` 对比 LIKE / contains / Bloom。

---

## 5. 推荐架构（本机）

```text
D:/duckdb_data/
  raw/                 # 原始 TXT（可 gitignore）
  lab.duckdb           # 持久 DuckDB（可选）
  parquet/lines/       # ZSTD Parquet（主查询面）
  tmp/                 # temp_directory
```

日常查询优先：

```sql
SELECT count(*)
FROM read_parquet('D:/duckdb_data/parquet/lines.parquet')
WHERE line = 'exact';
```

需要多次复杂 JOIN 时，再 `CREATE TABLE lab.lines AS SELECT * FROM read_parquet(...)`。

---

## 6. 快速自检清单

- [ ] `memory_limit=48GB`，`threads=16`，`preserve_insertion_order=false`
- [ ] `temp_directory` 在 NVMe 且空间充足
- [ ] 用 `COPY`/`read_csv` 批量导入，无逐行 INSERT
- [ ] 导入后 `CHECKPOINT`，并导出 Parquet
- [ ] 等值查询建索引；子串查询不指望索引
- [ ] `EXPLAIN ANALYZE` 验证计划
- [ ] 杀毒排除数据目录

---

## 7. 参考

- [Tuning Workloads](https://duckdb.org/docs/current/guides/performance/how_to_tune_workloads)
- [Memory Management](https://duckdb.org/2024/07/09/memory-management)
- [Working with Huge Databases](https://duckdb.org/docs/current/guides/performance/working_with_huge_databases)
- [CSV Import Tips](https://duckdb.org/docs/current/data/csv/tips)
- [Import Performance](https://duckdb.org/docs/current/guides/performance/import)
