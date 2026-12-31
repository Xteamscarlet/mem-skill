# 设计稿 v2：mem_search 同范式性能优化（批量 SQL / 连接复用 / 归一化预计算）

日期：2026-12-31 | v2（整合三角色审查：A 1C/6I/6M，B 4C/6I/7M，C 2C/8I/7M，Lead 逐条复跑核实）
BASE：86fe0de（main，已推送）| 分支：perf/mem-search-batch-conn-norm

## 1. 目标与反目标

目标：单查询 p50 ~70ms → ≤25ms（≥2.8x）。反目标（上位约束）：
- A1 纯关键词分数逐位不变（重锚基线 12 条，jieba=True，差<1e-9）。
- A2 snippet 逐字节相等（对 $H/reference_mem_search.py，优化前 schema5，冻结只读）。
- A3 算子语义与结果不变（性质断言 15 项 + **算子查询新旧全结果逐位对照**）。
- A4 16 用例 + 全部既有冒烟绿。
- A5 权重常量不动；逐日日志永不入索引；脚本与仓库 tests 零 zhxy 专名（文本级扫描）；零新硬依赖（import 白名单）。
- A6 自愈真实：schema/指纹变更自动重建；mtime 增量三分支；连接缓存不得使其失效。

## 2. 实测依据（含审查期新证）

- 400 次混合查询 avg 68.9/p50 71.5/p95 91.1ms；热点：SQL execute 占 57%（**实测旧实现单组查询 226 次 execute、OR 双组 142 次**，A 审查插桩）、regex 归一化 14%、字符串 12%、连接+init 4%。
- 微基准：SQLite N+1 22.8ms → 批量 IN 1.36ms；Redis/HNSW 已评估否决。
- 等价性 fuzz（Lead 复跑，800 例含 Σ/U+3000/U+200B/\r\n/tab）：**每段先 lower 再归一化 vs 旧整段 lower→归一化：0 不等价（逐字相等）**；先拼后 lower：170 不等价（块尾 Σ 的 final-sigma 跨块语境翻转，C 反例成立）。
- Windows 锁（Lead 复跑）：持有连接删库文件 WinError32；仅置 DB_OVERRIDE=None 不释放；close 后可删。匿名连接（未 close 的 sqlite3.connect）同样持锁。
- `IN ()` 空列表在 sqlite3 3.49.1 按假值处理不报错（B 证伪了加守卫的必要性）；空文件读 meta 抛 OperationalError（init 兜底必需）。
- 未定义域基线行为（必须保持）：k=0→[]；空查询→[]；--file 无命中→[]；纯排除组→[]。
- 旧实现大写短语真实命中：`道次 "currentprocessnum"`→2 条、`质保书 "cdata"`→3 条（若照 v1 字面 spec 不 lower 则归零，A1/A3 直接违反）。

## 3. 设计

### 3.1 连接复用 + init_schema 跳过（T1）
- 模块级 `_CONN: dict[str, sqlite3.Connection]`，**键 = str(Path(db_path).resolve())**（规范化，防相对/绝对同库双键）。
- connect()：命中缓存直接返回；未命中新建 → try 读 meta.schema_version（OperationalError→None）→ ≠SCHEMA_VERSION 才 init_schema → 入缓存。
- `close_connections()`：逐个 close（try/except）并**清空 _CONN 字典**（必须删键：否则 close 后再命中返回已关闭连接 → ProgrammingError，C-2 实测）；atexit.register。
- 移除 conn.close() 的全部调用点（逐行）：maybe_rebuild ms:292（改同连接 build 后返回原 conn）、build ms:358（commit 保留）、search ms:506/524/530/612、main --stats 路径 ms:689 **及其冗余 init_schema 调用 ms:683**（v1 遗漏，I-1：缓存后 close 缓存连接会毒化同进程后续 search）。search 内显式 init_schema 调用 ms:504/509/527 删除。
- **冻结参照模块无缓存无 close_connections API**（A 实测 hasattr=False）：smoke_snippet 对参照**不调用**新 API；如需防御用 `getattr(ms_ref, "close_connections", lambda: None)()`（C-1：照 v1 写必 AttributeError）。
- 测试纪律（硬规则）：close 必须发生在 `TemporaryDirectory.__exit__` **之前**（仅置 DB_OVERRIDE=None 仍锁文件，B 实测）；selftest 原本无 try/finally，须新建包裹（selftest:98-151）。精确位置表见 plan T1S6。

### 3.2 批量 SQL（T1）
- 每组 posting：qt 词项一次 `SELECT term, cid, tf FROM posting WHERE term IN (...)`，**分批 ≤900**（`_in_chunks(ids, size=900)` 命名辅助函数，可单测）；按 term 分组、每 term 行按 cid 升序 sort，按 qt.items() 原序遍历打分 → scores 插入序不变（Lead 实测 123 cid 插入序全等；逐词返回序即 cid 升序）。idf/公式逐字不动。
- 每组 chunk：scores 键集同样分批 IN → rows_map dict；遍历 scores.items() 查 dict，缺行 continue（同旧 fetchone None）。
- 空列表防御：qt 空/scores 空时跳过查询（`IN ()` 在 3.49.1 不报错，此为旧版本可移植防御，非当前 bug 修复）。
- **行序等价的完整守卫**（I-3）：新增 smoke_operator_parity.py——16 用例中 4 条算子查询 + 合成 OR 同分 tie 查询，新脚本 vs 参照脚本全结果 (score,file,heading,l0,l1,snippet) 逐位/逐字节对照；纯关键词 12 条由 smoke_scores 钉死（A1）。
- n_docs/doclen/manifest/--file cand 单条不动。

### 3.3 归一化预计算（T2，schema6）——v2 核心修正：**先 lower 再归一化**
- chunk 表加三列（**均为小写域**，落列前先 lower）：
  - `body_ns = re.sub(r"\s+", "", body.lower())`
  - `body_fl = re.sub(r"\s+", " ", body.lower()).strip()`
  - `body_low = body.lower()`
  TEXT NOT NULL DEFAULT ''。SCHEMA_VERSION="6"，指纹自愈自动重建。
- 父组聚合（零正文 regex）：
  - `agg_ns = re.sub(r"\s+", "", heading.lower()) + "".join(doc_parts.ns)`
  - `agg_fl = " ".join(x for x in [re.sub(r"\s+", " ", heading.lower()).strip()] + doc_parts.fl if x)`
  - `agg_low = (heading + "\n" + "\n".join(doc_parts.body)).lower()`（与旧逐字同式）
- `_group_passes(agg_ns, agg_fl, agg_low, phrases, excludes)`（**五参**，M-1）：短语 pl 已 lower → ph_ns/ph_fl 在小写域直接查 agg_ns/agg_fl；CJK 排除 el（lower）查 agg_ns；ASCII 排除 \b 查 agg_low。**禁止「先拼后 lower」变体**（sigma 反例，170/800 实测不等价）。
- 等价性命题（全部经 Lead fuzz 复跑）：agg_ns ≡ 旧 nospace（逐字相等）；agg_fl ≡ 旧 flat.strip()（逐字相等；ph_fl 已 strip → 匹配判定等价）；agg_low ≡ 旧 low（同式）。旧 flat 本身无 .strip()（ms:464），命题表述以 strip 后为准。
- 邻近加成用存储 body_low（逐块作用域与旧 body.lower() 完全一致）。
- smoke_norm 差分参照＝内联旧式实现（lower→sub 顺序逐字复刻）；用例必含：大写正文短语（currentprocessnum 型）、块尾 Σ＋下块字母开头（sigma 回归）、空 body/纯空白 body/空 heading/\r\n/tab/U+3000/U+200B、短语跨标题-正文边界、排除词跨续块拆字、跨换行 CJK 排除、ASCII 词边界、大小写。
- smoke_upgrade 双分支：①meta schema_version 写 "5" → search 触发 DROP 重建 → meta=6、三列在、命中；②**指纹分支**（I-4）：临时 HERE 副本改 mem_tags.json 字节 → search 触发重建 → meta tags_hash 更新。序列写明：参照脚本在独立临时路径建 schema5 库并退出 → 新脚本首查触发重建（M-6）。

### 3.4 结构守卫与计数口径（T1）
- smoke_sqlcount：**只包 Connection.execute**（不数 executescript/commit——trace callback 口径会把新实现计到 13>12 自红，B 实测 8 vs 13）；预热一次后清零再计；固定合成语料与用例规模（qt/命中 ≪900）；预算纯关键词单组 ≤12、OR 双组 ≤16（推演：固定 6 + 每组 2，单组 8、双组 10；only_file +1）。
- smoke_perf（T3 才引入，T1/T2 不存在，防未优化必红被误读）：从 $H 运行（HERE 有 mem_testcases.json，M-4）；N=200 混合；p50≤40ms exit 0 宽松守卫；严格目标 Lead 400 次基准验收。

## 4. 边界与风险清单（v2 扩充，全部有实证或测试钉点）
1. 缓存连接 × Windows 临时目录锁：close 必须在 TemporaryDirectory.__exit__ 前；匿名连接同锁（B 实测 WinError32）。
2. close_connections 必须清 _CONN 键（C-2：close 后命中返回已关闭连接 → ProgrammingError；smoke_scores:52→59 正是 build→search 序列）。
3. 同路径换库文件前 close（缓存持旧句柄）；换库场景由 smoke_upgrade 指纹分支覆盖。
4. IN 分批 ≤900：`_in_chunks` 单测（2500 项 vs 逐条全等）+ 小语料等价；空列表防御（可移植）。
5. 行序等价：posting 按（qt 序，cid 升序）重建 + chunk dict 查找不动插入序 + **算子查询逐位对照守卫**（I-3，含 OR cross 插入序与同分 tie）。
6. 空 body/纯空白 body/空 heading/空白变体：fuzz 800 例 0 不等价（先 lower 式）；smoke_norm 回归钉死。
7. sigma/final-sigma 跨块语境：先 lower 再归一化（唯一正确顺序）；sigma 用例入 smoke_norm。
8. init_schema 跳过条件：空文件 OperationalError→init（B 实测）；meta 版本不等→init+maybe_rebuild 兜底；IF NOT EXISTS 幂等。
9. atexit × CLI 三路径：--stats/--rebuild/查询走缓存后退出无锁（临时目录可删实测）。
10. 双模块：参照无缓存；新模块 close 不影响参照，反之亦然。
11. sqlcount 口径：只包 execute、预热后计（B 实测 trace 口径翻转红绿）。
12. 未定义域行为保持：k=0/空查询/--file 无命中/纯排除组 → []（基线已录，parity/冒烟覆盖）。
13. A5 钉死命令（I-5）：LOG_RE 测试（语料含 2026-12-31.md → manifest 无该文件）；常量行 git diff 核对（BASE..HEAD 常量行零改动）；专名文本扫描（grep -E "qa-domain|zhxy|综判|质保书|铸锭|封锁|CDATA" scripts/ tests/ 为空）；import 白名单（stdlib+可选 jieba）。
14. main() --stats 路径纳入缓存改造（I-1，ms:682-689）。
15. 预算数字依据：旧实现实测 226/142 次 execute；新实现推演 8/10；守卫 ≤12/≤16。

## 5. 验收
- selftest 16/16；smoke_scores 12/12 逐位；smoke_operator_parity 新旧全结果逐位；smoke_operators 15/15；smoke_snippet 2/2 逐字节（对冻结参照）；decay/portability/mtime/doclen 绿；smoke_sqlcount（≤12/≤16）/smoke_norm（含 sigma/大写）/smoke_upgrade（schema+指纹双分支）/LOG_RE/常量/专名/import 守卫全绿。
- Lead 400 次混合基准：p50 ≤25ms，报告优化前后对照（avg/p50/p95/max/qps + execute 次数）。
- 项目部署验收：selftest 16/0、--stats 243 块、schema6 重建一次、'综判 \"全量覆盖\"' 命中 §7（分数为重锚域新值）。
- 推送 origin/main；skill 回写字节相等；项目侧纯 LF 无 BOM；重锚基线注记更新。
