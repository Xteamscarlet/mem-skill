# 实施计划 v2：mem_search 同范式性能优化（整合三角色审查 + Lead 复跑裁定）

BASE：86fe0de | 分支：perf/mem-search-batch-conn-norm | spec v2：docs/superpowers/specs/2026-12-31-mem-search-perf-design.md
审查来源：review-A（1C/6I/6M）、review-B（4C/6I/7M）、review-C（2C/8I/7M），Lead 逐条复跑核实后整合；findings 全文见 .superpowers/sdd/2026-12-31-mem-search-perf/review-{A,B,C}/findings.md。
任务顺序：T1→T2→T3，每任务全新实现者＋两阶段评审，整分支终审。模型 bailian/qwen4-max 显式指定。

## 环境头（所有任务共用）
```powershell
$R = "D:\workspace\mem-skill"
$P = "D:\workspace\zhxy_mes"
$H = "$R\.superpowers\sdd\2026-12-31-mem-search-perf\deploy-test"
Set-Location $H
$env:PYTHONIOENCODING = "utf-8"
```
- 正本 $R\scripts\mem_search.py；selftest $R\scripts\mem_search_selftest.py；冒烟 $R\tests\smoke_*.py。
- $H 夹具：mem_search.py/selftest/smoke_*.py（仓库拷贝，改后重新拷贝同步哈希）、mem_testcases.json（zhxy 16+xftg 8）、mem_tags.json（12）、mem_alias.json（15）、baseline_scores.json（重锚 243 块域）、**reference_mem_search.py（优化前 schema5，冻结只读，无 close_connections API——禁止对其调用）**。
- Python：PowerShell `python`=D:\miniconda3\python.exe（jieba 0.42.1）；Git Bash python 无 jieba 禁用；PS 5.1 无 &&，逐条命令各自断言 $LASTEXITCODE -eq 0。
- 行尾：仓库工作区 CRLF 系 autocrlf=true，提交侧 LF 合规，禁手工转换；UTF-8 无 BOM。
- 三要素：改动函数中文注释 + `2026-12-31 | qwen4-max | WorkBuddy | <一句话>`（追加不覆盖）。
- 测试一律临时库（--db 指向 %TEMP% 下临时文件，不在 $H 留 test.sqlite 残留）；**finally 中先 close_connections() 再退出 TemporaryDirectory**（close 必须在 __exit__ 之前，仅置 DB_OVERRIDE=None 仍锁文件）；探针用后即删。

## Global Constraints（违反即 FAIL）
- A1 分数逐位：smoke_scores 对 baseline 差<1e-9（12 条全检，picked==12 守卫）。
- A2 snippet 逐字节：smoke_snippet 对 reference_mem_search.py（参照无缓存，不调其 close_connections；防御写法 `getattr(ms_ref,'close_connections',lambda:None)()`）。
- A3 算子语义与结果：smoke_operators 15/15 + **smoke_operator_parity 新旧全结果逐位**。
- A4 selftest 16/16 + decay/portability/mtime/doclen 绿。
- A5 权重常量不动；逐日日志永不入索引（LOG_RE 测试钉死）；scripts/tests 专名文本扫描为空；import 白名单（stdlib+可选 jieba）。
- A6 自愈真实：smoke_upgrade 双分支（schema 版本 + tags_hash 指纹）；mtime 三分支。
- 不引入服务进程/稠密向量/ES/Redis；保持未定义域行为（k=0/空查询/--file 无命中/纯排除组→[]）。

## Task 1：连接复用 + init_schema 跳过 + 批量 SQL + 三重守卫（sqlcount/parity/分批单测）

Files：Modify scripts/mem_search.py（connect/close_connections/search/build/maybe_rebuild/main --stats）、scripts/mem_search_selftest.py、tests/smoke_scores.py:67-68、smoke_snippet.py:87-89、smoke_operators.py:206-207、smoke_decay.py:77-78+106-107、smoke_mtime.py:85-86、smoke_portability.py:50-51、smoke_doclen.py:103-104+133-134；New tests/smoke_sqlcount.py、tests/smoke_operator_parity.py。
Interfaces：Produces `_CONN`（键=str(Path(db_path).resolve())）、`close_connections()`、`_in_chunks(ids, size=900)`；T2 消费 chunk SELECT 扩列点。

- [ ] S1 红：建 smoke_sqlcount.py——合成语料（固定规模，qt/命中≪900）建临时库，预热一次 search，取 ms._CONN 缓存连接**只包 Connection.execute** 计数（不数 executescript/commit），断言纯关键词单组≤12、OR 双组≤16；旧实现必红（实测 226/142）。建 smoke_operator_parity.py——4 条算子用例（"两条封锁入口语义分离"/综判 "全量覆盖"/质保书 -CDATA/铸锭号 OR zzqqxx 改用合成语料等价形）＋合成 OR 同分 tie 查询，新脚本 vs importlib 加载的 reference_mem_search.py 全结果 (score,file,heading,l0,l1,snippet) 逐位/逐字节断言（当前新旧同码必绿，作为 T1/T2 全程回归锚）。跑既有全套记录基线。
- [ ] S2 连接缓存：`_CONN={}`；connect() 命中返回；未命中新建→try 读 meta.schema_version（OperationalError→None）→≠SCHEMA_VERSION 才 init_schema→入缓存（键规范化 resolve）。`close_connections()`：逐个 try close + **清空字典删键**；atexit.register（import atexit）。
- [ ] S3 移除 conn.close() 全部调用点（逐行）：maybe_rebuild:292（同连接 build 后返原 conn）、build:358（commit 保留）、search:506/524/530/612、main --stats:689 及冗余 init_schema:683；search 内显式 init_schema:504/509/527 删除；空库/mtime 路径 build 后不重连（同缓存连接）。
- [ ] S4 批量 posting：qt 词项 `_in_chunks` 分批 `SELECT term, cid, tf FROM posting WHERE term IN (...)`→按 term 分组、每行表 cid 升序 sort→按 qt.items() 原序打分（idf/公式逐字不动）；qt 空跳过查询（防御）。
- [ ] S5 批量 chunk：scores 键集 `_in_chunks` 分批 IN→rows_map；遍历 scores.items() 查 map，缺行 continue；scores 空跳过查询（防御）。
- [ ] S6 harness 同步（精确位置见 Files 清单）：每个 finally 先 close_connections() 再退出 td；selftest 新建 try/finally 包裹（selftest:98-151）；smoke_snippet 对参照不调新 API（getattr 防御）；smoke_decay 两处 td 都加；smoke_doclen 双 DB_OVERRIDE 处都加。
- [ ] S7 分批单测：新增到 smoke_sqlcount 或独立小冒烟——`_in_chunks` 对 2500 项切分后展平==原序列、每片≤900；合成小语料下批量结果与逐条查询全等（抽 2 查询对照）。
- [ ] S8 A5 守卫：LOG_RE 测试（语料含 2026-12-31.md→manifest 无该文件、search 不命中）；常量核对（`git diff 86fe0de -- scripts/mem_search.py` 中 K1/B/PROX_SPAN/PROX_BONUS/MERGE_DECAY_K/MERGE_MIN_FACTOR/1.6/1.25/1.15 行零改动）；专名扫描（`Select-String -Pattern 'qa-domain|zhxy|综判|质保书|铸锭|封锁|CDATA' $R\scripts\*.py $R\tests\*.py` 仅允许出现在注释中的历史说明——按现状应为空，逐个核实）；import 白名单（stdlib+可选 jieba）。
- [ ] S9 绿：全套命令逐条断言 exit 0；临时目录清理成功（无锁残留）。
- [ ] S10 提交：`perf: 连接复用+init_schema 跳过+批量 SQL 消 N+1（sqlcount/parity/分批三守卫）`。

## Task 2：归一化预计算（schema6，先 lower 再归一化）+ 等价性守卫

Files：Modify scripts/mem_search.py（SCHEMA_VERSION/init_schema/build/search/_group_passes）、tests/smoke_doclen.py（如涉及）；New tests/smoke_norm.py、tests/smoke_upgrade.py。
Interfaces：Consumes T1 批量 chunk SELECT；Produces schema6 三小写域列、_group_passes 五参签名。

- [ ] S1 红：建 smoke_norm.py——内联旧式实现（**lower→sub 顺序逐字复刻**）作差分参照；用例：大写正文短语（"currentprocessnum" 型合成等价物）、块尾 Σ＋下块字母开头（sigma 回归）、空 body/纯空白 body/空 heading/\r\n/tab/U+3000/U+200B、短语跨标题-正文边界、排除词跨续块拆字、跨换行 CJK 排除、ASCII 词边界、大小写；断言新 _group_passes 五参判定==旧式判定，旧签名跑必红。建 smoke_upgrade.py 骨架（schema 分支现红）。
- [ ] S2 SCHEMA_VERSION="6"；init_schema chunk 加 body_ns/body_fl/body_low TEXT NOT NULL DEFAULT ''。
- [ ] S3 build INSERT 计算三列（**先 lower 再归一化**：body_ns=re.sub(r"\s+","",body.lower())；body_fl=re.sub(r"\s+"," ",body.lower()).strip()；body_low=body.lower()）。
- [ ] S4 search chunk SELECT 带三列；parts=(l0, body, ns, fl, low)；doc_parts 按 l0 排序仅匹配用；snippet 用 bodies 分数序不动。
- [ ] S5 父组聚合拼接（先 lower 式）：agg_ns=re.sub(r"\s+","",heading.lower())+"".join(doc ns)；agg_fl=" ".join(非空 of [re.sub(r"\s+"," ",heading.lower()).strip()]+doc fl)；agg_low=(heading+"\n"+"\n".join(doc body)).lower()。_group_passes 五参（agg_ns, agg_fl, agg_low, phrases, excludes）：短语（pl 已 lower）查 ns/fl；CJK 排除 el in agg_ns；ASCII \b 查 agg_low。**禁止先拼后 lower 变体**。
- [ ] S6 邻近加成 low=存储 body_low。
- [ ] S7 smoke_upgrade 双分支：①meta schema_version="5"→search→DROP 重建→meta=6、三列在、命中；②指纹分支——临时 HERE 副本（脚本+json 同目录）改 mem_tags.json 字节→search→重建→meta tags_hash 更新。另：参照脚本（独立临时路径）建 schema5 库退出→新脚本首查自动升 6 实测。
- [ ] S8 绿：全套+norm+upgrade+parity；分数 12/12 逐位；snippet 2/2 逐字节；parity 全绿。
- [ ] S9 提交：`perf: 归一化预计算 schema6（三小写域列，先 lower 再归一化）+ 等价性差分/升级双守卫`。

## Task 3：性能验收 + 文档 + 部署 + 推送 + 回写

Files：New tests/smoke_perf.py；Modify SKILL.md/README.md/assets/AGENTS.md；Deploy $P\.workbuddy\tools\{mem_search.py,mem_search_selftest.py}；Writeback C:\Users\lenovo\.agents\skills\mem\{scripts\*,SKILL.md,assets\*}；Modify $P\.workbuddy\memory\mem-search-system.md（schema6/性能数/close_connections/重锚基线）；$P\AGENTS.md 仅口径变化才改（WriteAllText 保 LF 无 BOM）。
- [ ] S1 tests/smoke_perf.py：**从 $H 运行**（HERE 有 mem_testcases.json）；argv 语料目录；临时库新鲜建索引；预热后 N=200 混合查询；打印 avg/p50/p95/max/qps；p50≤40ms exit 0 否则 1。零专名。**本任务才引入**（T1/T2 阶段不存在，防未优化必红被误读）。
- [ ] S2 Lead 基准：实现者 400 次混合报告数值，Lead 复跑；目标 p50≤25ms；报告优化前后对照（含 execute 次数 226→个位数）。
- [ ] S3 文档：SKILL.md 性能节（连接缓存/批量/预计算/schema6/close_connections 测试纪律/先 lower 口径）；README 特性补行；assets/AGENTS.md 通用描述（零专名）。
- [ ] S4 部署：git LF blob 物化两脚本→$P tools（纯 LF 无 BOM，哈希==blob）；项目验收：selftest 无参 16/0、--stats 243 块、schema6 重建日志一次、'综判 \"全量覆盖\"' 命中 §7（重锚域新值）。
- [ ] S5 回写 skill 8 件，字节==git blob。
- [ ] S6 项目记忆沉淀（mem-search-system.md：schema6、性能实测、close_connections、重锚 12 值、IN 分批 ≤900、先 lower 口径）。
- [ ] S7 提交文档（含 docs/superpowers/ 本 spec/plan）→ checkout main → merge --ff-only → push origin main → rev-parse 核实。
- [ ] S8 $H/SDD 工作区保留（Lead 终审后统一清）；自产临时物清干净。

## 验证命令（T1/T2 通用，逐条断言）
```powershell
$R = "D:\workspace\mem-skill"; $P = "D:\workspace\zhxy_mes"; $H = "$R\.superpowers\sdd\2026-12-31-mem-search-perf\deploy-test"; Set-Location $H; $env:PYTHONIOENCODING="utf-8"
python mem_search_selftest.py --mem "$P\.workbuddy\memory" --suite zhxy_mes --db "$env:TEMP\st_perf.sqlite" --rebuild; if ($LASTEXITCODE -ne 0) { throw "selftest 红" }
python smoke_scores.py baseline_scores.json "$P\.workbuddy\memory"; if ($LASTEXITCODE -ne 0) { throw "scores 红" }
python smoke_operators.py; if ($LASTEXITCODE -ne 0) { throw "operators 红" }
python smoke_snippet.py reference_mem_search.py "$P\.workbuddy\memory"; if ($LASTEXITCODE -ne 0) { throw "snippet 红" }
python smoke_operator_parity.py reference_mem_search.py "$P\.workbuddy\memory"; if ($LASTEXITCODE -ne 0) { throw "parity 红" }
python smoke_decay.py; if ($LASTEXITCODE -ne 0) { throw "decay 红" }
python smoke_portability.py; if ($LASTEXITCODE -ne 0) { throw "portability 红" }
python smoke_mtime.py; if ($LASTEXITCODE -ne 0) { throw "mtime 红" }
python smoke_doclen.py "$P\.workbuddy\memory"; if ($LASTEXITCODE -ne 0) { throw "doclen 红" }
python smoke_sqlcount.py; if ($LASTEXITCODE -ne 0) { throw "sqlcount 红" }
# T2 追加：
python smoke_norm.py; if ($LASTEXITCODE -ne 0) { throw "norm 红" }
python smoke_upgrade.py; if ($LASTEXITCODE -ne 0) { throw "upgrade 红" }
```
Expected：16/0；12/12 逐位；15/15；2/2 逐字节；parity 全等；四冒烟 exit 0；sqlcount ≤12/≤16；norm 0 不等价；upgrade meta=6+指纹更新。

## 审查裁定记录（Lead 已复跑核实关键事实）
- C-1 采纳：参照无 close_connections API（hasattr=False 实测）→ 不调参照新 API。
- I-1 采纳：main --stats:682-689 纳入改点。
- I-2 采纳：_in_chunks 单测（IN() 空集在 3.49.1 不报错，守卫降为可移植防御）。
- I-3 采纳：smoke_operator_parity 算子全结果逐位守卫。
- I-4 采纳：smoke_upgrade 增指纹分支。
- I-5 采纳：LOG_RE/常量 diff/专名扫描/import 白名单四钉死。
- I-6/C-1/B-C3 采纳并裁定唯一正确式：**先 lower 再归一化**（fuzz 800 例 0 不等价；后 lower 式 170 例含 sigma 反例）；agg_fl 命题以 old flat.strip() 为准。
- C-2 采纳：close_connections 清 _CONN 键；build→search/换库序列入测试。
- C-B1 采纳：close 必须在 TemporaryDirectory.__exit__ 前；harness 精确行号清单入 T1S6。
- C-B2 采纳：sqlcount 只包 execute、预热后计数（trace 口径 13>12 自红实测）。
- C-I1（sigma）采纳：sigma 回归用例入 smoke_norm。
- 未定义域基线：k=0/空查询/--file 无命中/纯排除组→[]（Lead 实测），入 parity 断言面。
- 预算依据更新：旧实现实测 226/142 次 execute，新实现推演 8/10，守卫 ≤12/≤16。