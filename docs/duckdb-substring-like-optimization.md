# 子串模糊匹配优化：`LIKE '%x%'`

适用前提（已确认）：

- 查询形态：**字符串模糊匹配** `LIKE '%keyword%'`（任意位置子串）
- 单行长度：最短 &lt; 500，最长约 **1000–2000** 字符
- 数据量：约 **10GB** 级已感慢；目标规模可达约 **1TB**；硬件为 9950X3D / 64GB / 4TB NVMe

---

## 1. 先讲清楚预期

| 事实 | 含义 |
|------|------|
| `LIKE '%x%'` / `contains(line,x)` **不能**用 ART B-Tree 索引 | 没有「从中间开始」的树查找 |
| 未建辅助结构时，引擎必须 **读完整列并做字符串搜索** | 10GB 就是在扫约 10GB 有效字符（再加解压） |
| 行长 500–2000 时，全表行数大约 `10GB / 平均行长` | 均长 800→约 1300 万行；均长 1200→约 800 万行 |
| 若把匹配到的海量行 `SELECT *` 全部拉回客户端 | 往往比「扫描」更慢（结果物化/网络/内存） |

在你这台机器上，**调优后的全表 `count(*) + contains`** 合理目标大致是：

- 本地微基准（约 10 万行、行长分布贴近你的场景）：`contains` 约 **0.1s**
- 外推到约 **800 万～1500 万行（~10GB）**：常见为 **数秒～十几秒**
- 实测参考（ZSTD Parquet + `contains`）：约 **20GB ≈ 3s，40GB ≈ 10s** → 接近线性扫表；再拆文件也**不会**把 40GB 扫成「只扫一半」
- 若到 **分钟级**：优先查杀毒扫描、`threads`、是否 `ILIKE`、是否无界 `SELECT *` 拉回海量命中行、是否未持久化/未压缩

若业务要求 **百毫秒级交互**，单靠 DuckDB 裸扫通常不够，需要 **Bloom / N-gram** 或 **外部检索引擎**（Tantivy / ES / OpenSearch）。

---

## 1.1 多 Parquet 拆分：有没有用？

| 做法 | 对 `contains` / `LIKE '%x%'` 的真实效果 |
|------|----------------------------------------|
| 拆成多个 `.parquet` + `read_parquet('dir/*.parquet')` | **吞吐略好**（多文件并行打开），但总扫描字节量不变；40GB 仍要读约 40GB 有效列数据 |
| Hive/目录按「无关维度」分区 | **无谓词时零收益**；只有查询能带上分区键时才少读文件 |
| 单文件 vs 多文件 | 你看到的「越大越慢」是预期现象；拆分不能打破 O(数据量) |

因此：**拆分适合增量导入与并行 IO，不是子串查询的主优化手段。** 要明显快于「秒级～十几秒」，请走下文阶梯 B/C/D。

可选微优化（仍是全表扫量级）：

- `SET threads = 20`～`24`（子串偏 CPU；用 `EXPLAIN ANALYZE` 对比）
- 若 CPU 解压成瓶颈、盘很富余：试 **SNAPPY** 或未压缩 Parquet（换磁盘换 CPU）
- 始终 `count(*)` / `LIMIT`，禁止无界 `SELECT *`
- 查询：`contains(line, kw)` 优于反复 `LIKE '%kw%'`

---

## 2. 优化阶梯（按投入从小到大）

### 阶梯 A — 零结构：把全表扫描跑快（必做）

```sql
SET memory_limit = '48GB';
SET threads = 16;   -- 子串扫描偏 CPU，可试 20～24
SET preserve_insertion_order = false;

-- 1) 用 contains，语义同 LIKE '%kw%'，计划更直观
-- 2) 长度预过滤（极短关键字收益小，但成本几乎为 0）
-- 3) 只要 count 或 LIMIT，禁止无界 SELECT *

SELECT count(*) 
FROM raw_lines
WHERE length(line) >= length('keyword')
  AND contains(line, 'keyword');

SELECT id, line
FROM raw_lines
WHERE length(line) >= length('keyword')
  AND contains(line, 'keyword')
LIMIT 100;
```

建议：

- 主数据放 **持久 `.duckdb` 或 ZSTD Parquet**（压缩 + 并行扫）
- **不要**对 `line` 建 ART 索引指望加速 `LIKE '%x%'`（浪费空间与导入时间）
- 大小写不敏感：不要每次 `contains(lower(line), lower(kw))`；应物化 `line_lower` 列（多占一份磁盘）
- 复用连接；用 `EXPLAIN ANALYZE` 看是否单线程、是否 spill

脚本：`scripts/duckdb/08_query_substring.py --mode scan`

### 阶梯 B — Bloom 签名过滤（推荐，10GB 级可落地）

为每一行预计算 **字符 N-gram 的 Bloom 指纹**（默认 3-gram，1024 bit）。

查询时：

1. 从 `keyword` 抽出全部 3-gram  
2. 若任一 gram 不在 Bloom 中 → 行必不匹配（可跳过）  
3. 对候选行再 `contains(line, keyword)` 做精确确认  

特点：

- 额外存储大约 **行数 × 128 字节**（1024 bit）量级；千万行约 **1～2GB** 级，远小于「全量 trigram posting」
- 关键字 **越长**，Bloom 越容易淘汰假阳性，加速越明显  
- 关键字极短（1～2 字符，不足 1 个 3-gram）时 **退化成全表扫描**

脚本：

```powershell
uv run python scripts\duckdb\06_prepare_lines_with_id.py
uv run python scripts\duckdb\07_build_bloom_filter.py
uv run python scripts\duckdb\08_query_substring.py --mode bloom --keyword "your_kw"
```

### 阶梯 C — N-gram 倒排（可选，磁盘换速度）

把所有 3-gram（或 4-gram）做成 `gram_hash → list(id)` 倒排。

- 查询时取关键字里 **文档频率最低** 的若干 gram，交集得到候选 id，再 `contains` 确认  
- 行长 500–2000、数据 10GB 时，中间展开可达 **数十亿 gram 出现次数**，索引体积常到 **数十 GB～更大**，构建也耗时  
- 适合：磁盘充裕、关键字通常较长（≥6～8）、可接受长时间构建  

脚本：`scripts/duckdb/07_build_ngram_index.py`（先用 `--limit-rows` 小规模验证）

### 阶梯 D — 外部检索引擎（要亚秒交互时）

| 方案 | 适用 |
|------|------|
| Tantivy / Meilisearch（n-gram tokenizer） | 单机、要倒排与高并发查询 |
| OpenSearch / Elasticsearch | 已有集群、要分布式与运维体系 |
| DuckDB 只负责 ETL / 离线分析 | 在线模糊搜走专用引擎 |

架构：`TXT → Parquet/DuckDB（分析）` + `同一份数据 → 搜索引擎（模糊查询）`。

---

## 3. 针对你行长分布的参数建议

| 参数 | 建议 | 原因 |
|------|------|------|
| N-gram 大小 `n` | **3**（默认） | 中文/英文混排都常见；`n=4` 更省 posting、但对短关键字更不友好 |
| Bloom 位数 `m` | **1024**（可试 2048） | 行最长 2000 时，1024 bit 假阳偏高但仍能砍掉大量行；内存紧用 1024，要更高召回精度用 2048 |
| Bloom 哈希个数 `k` | **3** | 与 1024 bit 较匹配；构建更快 |
| Bloom 构建 | **多进程，可过夜** | Python 构建在高熵长文本上偏慢；9950X3D 用 `--workers 16`。构建一次、查询多次 |
| `threads` | **16～24** | 子串扫描吃 CPU；过高（32）可能因超线程争用变慢 |
| 结果 | **先 count / LIMIT 100** | 匹配行一多，导出比扫描更贵 |

粗算行数：

```text
rows ≈ 10e9 字节 / avg_row_bytes
avg_row_bytes ≈ avg_chars（UTF-8 英文≈1，中文常≈3）
```

---

## 4. 错误用法 vs 推荐用法

```sql
-- 慢且易爆内存：无界拉回
SELECT * FROM raw_lines WHERE line LIKE '%abc%';

-- 推荐：计数
SELECT count(*) FROM raw_lines
WHERE length(line) >= 3 AND contains(line, 'abc');

-- 推荐：分页样例
SELECT id, line FROM raw_lines
WHERE length(line) >= 3 AND contains(line, 'abc')
LIMIT 100 OFFSET 0;

-- 有 Bloom 时（由脚本生成 SQL / 或见 08_query_substring.py）
-- 先 bloom 候选，再 contains 确认
```

大小写：

```sql
-- 若需要 ILIKE 语义：导入时物化
ALTER TABLE raw_lines ADD COLUMN line_lower VARCHAR;
UPDATE raw_lines SET line_lower = lower(line);
-- 查询 contains(line_lower, lower('Keyword'))
```

---

## 5. 基准怎么跑

```powershell
# 合成数据（行长约 200～1800，贴近你的分布）
uv run python scripts\duckdb\09_benchmark_substring.py --rows 300000 --keyword "abc12"

# 对已有库
uv run python scripts\duckdb\09_benchmark_substring.py --db $env:DUCKDB_DATA_ROOT\lab.duckdb --keyword "真实关键字"
```

对比项一般包括：`LIKE`、`contains`、`contains+length`、`bloom+contains`。

---

## 6. 决策表

| 目标延迟 / 数据量 | 推荐 |
|----------|------|
| ≤40GB，能接受数秒～十几秒 | 阶梯 A（调优全表扫） |
| ≤约 100GB，希望明显快于裸扫 | 阶梯 B Bloom（先在本机试） |
| 关键字长、磁盘多、可长时间构建 | 阶梯 C 倒排（先小规模验证体积） |
| **约 1TB，或必须秒级/亚秒交互** | **阶梯 D 外部搜索（主路径）**；DuckDB 只做 ETL/等值/聚合 |

**结论：** 慢的主因是查询语义（中间模糊匹配），不是「机器算不动一次」。多 Parquet 拆分解决不了「扫全量」。**到约 1TB 时，不要再指望 DuckDB 全表 `contains` 做交互查询**——见下一节。

---

## 7. 约 1TB 规模：该怎么选？

### 7.1 用你已有实测外推

| 规模（ZSTD Parquet + `contains`） | 粗估延迟 |
|----------------------------------|----------|
| ~20GB | ~3s（你已测） |
| ~40GB | ~10s（你已测） |
| ~1TB（约 25×40GB） | **约数分钟级**（线性外推；缓存更差时往往更慢） |

行数粗算（均长 ~1KB）：`1e12 / 1000 ≈ 10 亿行`。在 64GB 内存上，这已经超出「舒适交互扫表」区间。

盘空间也要算进副本：原文/ Parquet / 临时溢出 / 搜索索引常要 **2～3× 有效数据**；4TB NVMe 上放满 1TB 原文后余量很紧，需规划「冷热分层」或只保留 Parquet + 索引。

### 7.2 各阶梯在 1TB 上的现实性

| 阶梯 | 1TB 上是否够用 | 说明 |
|------|----------------|------|
| A 裸扫 | ❌ 交互不可用 | 每次查询分钟级；可做离线批处理/抽样 |
| B Bloom | ⚠️ 有帮助但不够当主路径 | 签名约 `行数×128B` → 十亿行约 **百 GB 级**额外盘；仍要扫签名+对候选 `contains`，难到亚秒 |
| C N-gram 倒排（自建） | ⚠️ 体积/构建成本极高 | 行长 500–2000 时 posting 可达 **数 TB**，本机 4TB 盘容易顶满 |
| D 专用搜索引擎 | ✅ **推荐主路径** | 倒排/N-gram 为子串检索设计；DuckDB 保留分析面 |

### 7.3 推荐架构（1TB）

```text
源 TXT（可分片）
    ├─→ ZSTD Parquet / DuckDB     # ETL、等值、聚合、抽样、导出
    └─→ 搜索引擎索引（主模糊查）  # Tantivy / Meilisearch / OpenSearch
              ↑
         查询 API：子串 / 分页 / 高亮
```

选型建议：

| 方案 | 何时选 |
|------|--------|
| **Tantivy**（Rust）或 **Meilisearch**（n-gram tokenizer） | 单机优先、要可控、运维简单；先用一份 50～100GB 切片验证 QPS/延迟/索引体积 |
| **OpenSearch / Elasticsearch** | 已有集群经验、要分片副本、多用户、运维体系 |
| 仅 DuckDB | 只做夜间批扫、`USING SAMPLE`、或带强过滤条件的局部查 |

### 7.4 在「还必须用 DuckDB」时的减负手段

这些不能把 1TB 变成全库亚秒，但能让**单次查询扫得少**：

1. **强制二级过滤**：导入时带上 `source` / `batch_id` / `dt` / `hash_bucket`，查询必须带范围（例如只查某天、某来源）。无维度时无法剪枝。  
2. **按维度分目录 Parquet**：`parquet/dt=2026-07-29/*.parquet`，谓词能下推到文件级。  
3. **抽样探查**：`USING SAMPLE 1%` 先看关键字是否常见，再决定是否全量。  
4. **异步任务**：HTTP/UI 提交任务 ID，后台扫完再取结果（符合「长任务不阻塞」约定）。  
5. **结果永远 LIMIT**：禁止无界拉回匹配行。

### 7.5 落地顺序（建议）

1. 继续用现有流水线把数据落成 **分片 Parquet**（便于增量与搜索侧批量喂数）。  
2. 选一台搜索引擎，用 **50～100GB 真实样本** 建 n-gram 索引，测：索引体积、构建时间、典型关键字延迟。  
3. 确认延迟达标后，再全量建索引；DuckDB 侧保留等值/统计，不再承担全库模糊主路径。  
4. 若样本索引已 &gt; 盘可用空间的 50%，优先换引擎参数（更大 n、更短字段、丢弃过短 gram）或加盘/集群，而不是硬上自建阶梯 C。
