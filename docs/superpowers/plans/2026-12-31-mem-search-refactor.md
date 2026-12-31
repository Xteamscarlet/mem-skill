# mem_search 重构实施计划（v2 — 三角色审查后修订）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> v2 修订依据：review-A/B/C findings（Lead 已亲自复跑核实）。修订点见各任务「v2」标注与 ledger Rulings。

**Goal:** 给 mem_search.py 做三项改进（doclen 落表 / 标签别名外置 json / 短语布尔算子），修复 mtime 增量死代码，把仓库对齐到项目当前+改进并推送同步。

**Architecture:** 单文件 Python + SQLite 倒排，BM25 稀疏打分。算子在查询解析层（引号感知 OR 切组→组内短语/排除），过滤在父标题组粒度，组内 merge+decay 后跨组 max；schema 升 5 触发自动重建；项目专名沉 json，脚本零专名。

**Tech Stack:** Python 3.12（stdlib，jieba 可选）、SQLite、PowerShell 5.1、git。

**Spec:** `docs/superpowers/specs/2026-12-31-mem-search-refactor-design.md`

## 路径 legend（赋值语句）

```powershell
$R = "D:\workspace\mem-skill"
$P = "D:\workspace\zhxy_mes"
$H = "$R\.superpowers\sdd\2026-12-31-mem-search-refactor\deploy-test"
```
- 正本脚本 `$R\scripts\mem_search.py`；selftest `$R\scripts\mem_search_selftest.py`；冒烟 `$R\tests\smoke_*.py`
- 项目语料 `$P\.workbuddy\memory`（16 md / 237 块）；项目用例 `$P\.workbuddy\tools\mem_testcases.json`（套件 `zhxy_mes`，marker `qa-domain-pitfalls.md`）
- `$H` 夹具（不入 git）：mem_search.py / mem_search_selftest.py / smoke_*.py（仓库拷贝）、mem_testcases.json、mem_tags.json（zhxy 12 条）、mem_alias.json（zhxy 15 条）、baseline_scores.json（Lead 已取，jieba=True 新鲜建库基线）、baseline.sqlite

## Global Constraints

- 纯关键词查询结果与分数逐位不变；由 `smoke_scores.py` 对 baseline_scores.json 逐位断言（1e-9）钉死，非仅 file/head 回归（v2/C-I2）。既有 12 用例原样通过。
- 分数基线仅在 **jieba=True** 状态内成立；smoke_scores 断言 `ms.HAVE_JIEBA==True`，否则 skip 并提示（v2/C-U3）。
- 保留并**真正落实**自愈：schema/指纹变更自动全量重建；**md mtime 增量**（v2 修复死代码，C-I4）；逐日日志 `^\d{4}-\d{2}-\d{2}\.md$` 永不入索引。
- 权重不变：K1=1.5,B=0.75；标题×1.6/标签×1.25/文件名×1.15/邻近×1.12(PROX_SPAN=300)/续块降权 MERGE_DECAY_K=0.12,MERGE_MIN_FACTOR=0.5。
- 脚本零 zhxy_mes 专名；仓库 tests/ 冒烟一律合成语料（可移植），zhxy 绑定用例只在项目 testcases 与 $H 夹具（v2/A-I5）。
- 零硬依赖（jieba 可选）；源文件 UTF-8 无 BOM。**仓库工作区 CRLF 系 core.autocrlf=true，提交侧 LF 即合规，禁手工转换行尾**；项目侧文件保持纯 LF（v2/A-M3,C-M7）。
- 每个改动函数加中文注释 + 变更三要素 `2026-12-31 | qwen4-max | WorkBuddy | <一句话>`（追加不覆盖）。
- shell PS 5.1；跑 python 设 `$env:PYTHONIOENCODING="utf-8"`；测试用 `--db`/DB_OVERRIDE 临时库零污染。**T4 Step3 为部署验收，允许触发真实库一次性 schema5 重建**（v2/A-M5,C-M5）。
- 不引入服务进程/稠密向量/Elasticsearch。

## Review Focus（v2 已落到任务测试）

1. 未闭合引号/空短语/孤立 `-`/尾随 `-` → 不崩溃按 plain 或忽略。（T3 smoke）
2. 词中连字符 `qa-domain-pitfalls` → 非排除。（T3）
3. 引号内 OR → 字面量；首/尾/连续 OR、小写 or → 容错（小写 or 走 plain）。（T3）
4. 旧 schema-4 库升 5：DROP 重建加 doclen 列、meta 保留；doclen==SUM(tf) 全等；**avgdl 过滤 doclen>0 保旧域**（零词块语料分数不变）。（T2）
5. 排除清空候选→[]（合成语料）；**短语跨换行/跨续块命中**（双通道归一 + 父组粒度过滤）。（T3）
6. **md 编辑后不手动重建即可检索新词**（mtime 增量修复）。（T2）
7. CLI 裸 `-词` 不被 argparse 拦截 exit 2。（T3）
8. 纯查询单组路径 parse_query text==原 q；qraw 多重集不去重、加成用每组自己的 qraw。（T3）

## 验证命令模板

```powershell
$env:PYTHONIOENCODING="utf-8"
Copy-Item "$R\scripts\mem_search.py" "$H\mem_search.py" -Force
Copy-Item "$R\scripts\mem_search_selftest.py" "$H\mem_search_selftest.py" -Force
Copy-Item "$R\tests\smoke_*.py" "$H\" -Force
python "$H\mem_search_selftest.py" --mem "$P\.workbuddy\memory" --suite zhxy_mes --db "$H\test.sqlite"
python "$H\smoke_scores.py" "$H\baseline_scores.json" "$P\.workbuddy\memory"
```
Expected: selftest 通过 12/失败 0（T3 后 16）；smoke_scores exit 0（分数逐位相等）。

---

### Task 1: 基线对齐（补续块降权）+ 标签别名外置 json

**Files:**
- Modify: `$R\scripts\mem_search.py`
- Create: `$R\assets\mem_tags.json`(`{}`)、`$R\assets\mem_alias.json`(`{}`)
- Create: `$R\tests\smoke_portability.py`、`$R\tests\smoke_decay.py`、`$R\tests\smoke_scores.py`
- Create（夹具）: `$H\mem_tags.json`(zhxy 12)、`$H\mem_alias.json`(zhxy 15)

**Interfaces:**
- Produces: `load_tags(mem_dir)->dict`（json+文件名/首标题兜底，无内置表）；`load_alias()->dict`（json-only）；`source_fingerprint()->str`（schema+两 json 字节）；`SCHEMA_VERSION="4"`；`MERGE_DECAY_K,MERGE_MIN_FACTOR=0.12,0.5` + search 续块降权重排（照项目当前 459-487）。
- Consumes: 无。

- [ ] **Step 1: 夹具 + 转写断言**

拷项目 selftest/testcases → `$H`（Lead 已预置，核实）。从 `$P\.workbuddy\tools\mem_search.py:72-121` **逐键转写** BUILTIN_TAGS→`$H\mem_tags.json`（**12 条，非 16**；多行隐式拼接须字节级一致）、BUILTIN_ALIAS→`$H\mem_alias.json`（15 条）。转写后断言 `json.load(mem_tags.json)==dict(项目ms.BUILTIN_TAGS)`、alias 同理（v2/A-I3,C-I7）。4 个无标签文件（cold-rolling/low-power/multi-agent/support-docs）继续走兜底，**禁补造标签**。

- [ ] **Step 2: 写红测（基线必失败）**

`$R\tests\smoke_decay.py`（stdlib 合成语料）：构造一个超长标题节（>1800 字，切出多续块，泛词高频）vs 一个精准短块；断言降权后精准短块排前（基线 schema3 无 MERGE_DECAY_K → 失败）。
`$R\tests\smoke_portability.py`：合成 2 md 通用语料，无 json，断言 search 非空不报错 + `not hasattr(ms,"BUILTIN_TAGS") or ms.BUILTIN_TAGS=={}`（基线已空，此条绿；红测主力是 smoke_decay）。
`$R\tests\smoke_scores.py`（argv: baseline_json, corpus）：import 同目录 mem_search，断言 HAVE_JIEBA==True（否则 skip exit 0 带提示），DB_OVERRIDE 临时库新鲜建索引，读同目录 mem_testcases.json 的 zhxy 套件，逐用例断言 `abs(search(q,n)[0].score - baseline["scores"][q]) < 1e-9`。

- [ ] **Step 3: 跑红测确认失败**

Run: 拷脚本/冒烟到 `$H`；`python "$H\smoke_decay.py"`（FAIL，基线无降权）；`python "$H\smoke_scores.py" "$H\baseline_scores.json" "$P\.workbuddy\memory"`（基线 schema3 无降权 → 分数不符 FAIL）。

- [ ] **Step 4: 改脚本**

- 补 `MERGE_DECAY_K,MERGE_MIN_FACTOR=0.12,0.5`；search 续块合并后按 `max(MERGE_MIN_FACTOR,1/(1+MERGE_DECAY_K*merged))` 降权、按组分重排再取 top-k；`SCHEMA_VERSION="4"`。
- 删 `BUILTIN_TAGS`/`BUILTIN_ALIAS`。
- `load_tags`：`tags={}` 起读 `HERE/mem_tags.json`（str 值）+ 兜底不变；`load_alias`：`alias={}` 起读 `HERE/mem_alias.json`（list 值）。
- `source_fingerprint`：仅 SCHEMA_VERSION + 两 json 字节（删内置 repr）。
- 改动函数加变更三要素。

- [ ] **Step 5: assets 模板**

`$R\assets\mem_tags.json`=`{}`；`$R\assets\mem_alias.json`=`{}`。

- [ ] **Step 6: 跑回归 + 全冒烟确认通过**

Run: 验证模板（12 用例）+ smoke_decay + smoke_portability + smoke_scores。
Expected: 通过 12/失败 0；三冒烟 exit 0；smoke_scores 分数逐位相等。

- [ ] **Step 7: Commit**

```powershell
git -C $R add scripts/mem_search.py assets/mem_tags.json assets/mem_alias.json tests/smoke_portability.py tests/smoke_decay.py tests/smoke_scores.py
git -C $R commit -m "refactor: 对齐续块降权 + 标签别名外置 json（脚本零专名）+ 分数快照冒烟"
```

---

### Task 2: doclen 落表（schema 5）+ avgdl 保旧域 + mtime 增量修复

**Files:**
- Modify: `$R\scripts\mem_search.py`
- Create: `$R\tests\smoke_doclen.py`、`$R\tests\smoke_mtime.py`

**Interfaces:**
- Consumes: T1 build/search/init_schema/SCHEMA_VERSION。
- Produces: `chunk.doclen INTEGER NOT NULL DEFAULT 0`；`SCHEMA_VERSION="5"`；search `doclen={cid:dl for cid,dl in conn.execute("SELECT id,doclen FROM chunk")}`，**avgdl 仅统计 doclen>0 的块**（v2/C-I3）；search/maybe_rebuild 增加 **md mtime 检查触发 build(rebuild=False)**（v2/C-I4）。

- [ ] **Step 1: 写失败测试**

`$R\tests\smoke_doclen.py`（argv corpus）：新鲜建索引，逐 cid 断言 `chunk.doclen==(SELECT SUM(tf) FROM posting WHERE cid=chunk.id)`；**另建含纯数字零词块的合成语料，断言 avgdl（doclen>0 口径）与旧 SUM(tf) GROUP BY 口径全等**（v2/C-I3）。
`$R\tests\smoke_mtime.py`（合成语料）：建索引后编辑某 md 加入新词 zzzqq 并 bump mtime，**不手动重建**直接 search('zzzqq') 断言非空（基线死代码 → FAIL）。

- [ ] **Step 2: 跑确认失败**

Run: `python "$H\smoke_doclen.py" "$P\.workbuddy\memory"`（FAIL 无列）；`python "$H\smoke_mtime.py"`（FAIL 死代码）。

- [ ] **Step 3: 实现**

- `SCHEMA_VERSION="5"`；init_schema chunk 加 `doclen INTEGER NOT NULL DEFAULT 0`。
- build：`if rebuild:` 先 `DROP TABLE IF EXISTS chunk;posting;manifest;` 再 init_schema（meta 保留）。
- chunk 插入：`tf_map=terms_of(body+"\n"+heading)`；`doclen=sum(tf_map.values())`；INSERT 含 doclen；posting 用 tf_map。
- search：doclen 改读 chunk 表；`avgdl=sum(dl for dl in doclen.values() if dl>0)/max(1,count(dl>0))`（保旧域）。
- **mtime 增量修复**：search 在 maybe_rebuild 后，比对 manifest mtime 与磁盘 md mtime（含新增/删除文件），有变化则 `build(mem_dir, rebuild=False)` 再重读 conn。maybe_rebuild 仍管 schema/指纹。
- 改动函数加变更三要素。

- [ ] **Step 4: 跑回归 + 冒烟 + 性能参考**

Run: 验证模板（12 用例 + smoke_scores 逐位相等）+ smoke_doclen + smoke_mtime。
性能：记录 selftest 耗时多轮中位数作**参考指标**（非硬门，v2/C-M4）。
Expected: 通过 12/失败 0；smoke_scores exit 0；smoke_doclen/mtime exit 0。

- [ ] **Step 5: Commit**

```powershell
git -C $R add scripts/mem_search.py tests/smoke_doclen.py tests/smoke_mtime.py
git -C $R commit -m "perf: doclen 落表 schema5 + avgdl 保旧域 + 修复 mtime 增量自愈"
```

---

### Task 3: 短语/排除/OR 算子 + selftest 全面扩展 + 新用例

**Files:**
- Modify: `$R\scripts\mem_search.py`（parse_query + search 多组 + CLI parse_known_args）
- Modify: `$R\scripts\mem_search_selftest.py`（pick_suite/need/hit/打印 全面兼容 files/head_not；--testcases 贯穿）
- Create: `$R\tests\smoke_operators.py`（合成语料，可移植）
- Modify（夹具）: `$H\mem_testcases.json` 加 4 用例

**Interfaces:**
- Consumes: T2 search/doclen/mtime。
- Produces:
  - `parse_query(q:str)->list[dict]`，每组 `{"text":str,"phrases":[str],"excludes":[str]}`。**顺序：引号感知按 `\s+OR\s+` 切组（引号内 OR 字面量）→ 组内提取闭合 `"..."` 为 phrases、token 首位 `-词` 为 excludes、其余 plain**。未闭合引号整体并入 plain 仍参与切组；空短语/孤立 `-`/首尾连续 OR 忽略；空组/纯 OR 组丢弃；小写 or 走 plain。无算子输入 → 单组且 `text==q`（原样透传，不规范化空白）。
  - search：每组 `query_terms(group_text + " " + " ".join(phrases), alias)` 打分（BM25+结构+邻近，**qraw 用每组自己的 list 推导，多重集不去重**）；**先按 (file,父标题) 聚合续块**，在聚合 flatten(heading+所有 body) 上做短语/排除过滤（**短语双通道：`re.sub(r"\s+","",text)` 子串 OR 单空格扁平子串**；排除：含任一 CJK 走子串、纯 ASCII 走 `\b` 词边界；**排除/短语均不做别名展开**，别名只作用于打分文本）；**组内 merge+decay** 后跨组按父组 key 取 max，再全局 top-k（v2/B-I4,I7,C-I8）。snippet 用跨组 qraw 拼接（多重集）。
  - CLI：`main()` 用 `parse_known_args`，未知 `-词` 回收进 query（v2/B-I2）。
  - selftest：`pick_suite`:46 与 `main`:79 文件集合改 `c.get("file")`+`c.get("files",[])` 并集滤 None；打印 104/108/119 改 `.get` 兜底；`hit()` 支持 `files`（命中其一）与 `head_not`（**全称：所有 top-n 标题都不含**，v2/C-M6）；`--testcases PATH` 贯穿 pick_suite 与 main（v2/B-I6）。

- [ ] **Step 1: 写失败测试 + 新用例**

`$R\tests\smoke_operators.py`（合成语料，自建 md 覆盖性质，**零 zhxy 专名**）断言：
- 短语跨换行：md  body 含「边界短语\n命中测试」，`search('"边界短语命中测试"')` 非空（双通道）。
- 短语跨续块：长节切续块，短语跨父+续块边界，父组聚合后命中。
- 排除清空：合成语料仅含「判定」相关块，`search('判定 -判定')==[]`。
- 排除非存在词不影响：`search('判定 -zzqqxx')` 非空。
- 词中连字符：`search('qa-domain-pitfalls')` 不崩溃非空（合成 md 含该串）。
- 容错：`search('"')`/`search('""')`/`search('-')`/`search('A OR')`/`search('OR A')`/`search('A OR OR B')` 不崩溃。
- 引号内 OR：`parse_query('"A OR B"')` 单组且 phrases 含「A OR B」（结构断言，v2/B-M4）。
- 无算子恒等：`parse_query('综判 add')[0]["text"]=='综判 add'`。
- CLI：subprocess 跑 `mem_search.py 质保书 -CDATA --db tmp --mem corpus` 不 exit 2（parse_known_args）。
`$H\mem_testcases.json` zhxy 套件加（v2/C-I1 修正 OR 期望）：
```json
{"q": "\"两条封锁入口语义分离\"", "file": "qa-domain-pitfalls.md", "head": "两条封锁入口", "n": 1},
{"q": "综判 \"全量覆盖\"", "file": "qa-domain-pitfalls.md", "head": "综合判定", "n": 2},
{"q": "质保书 -CDATA", "file": "qa-certificate-report.md", "head_not": "CDATA", "n": 3},
{"q": "铸锭号 OR zzqqxx", "files": ["qa-flow-and-process-detail.md"], "n": 1}
```
（O1 用死分支 zzqqxx 保证 top1=flow 确定性；活分支 OR 性质放 smoke：top1∈相关集。）

- [ ] **Step 2: 跑确认失败**

Run: 验证模板（selftest 现版遇 files-only 用例 KeyError → FAIL）+ smoke_operators（FAIL）。

- [ ] **Step 3: 实现 parse_query + search 多组 + CLI**

按 Interfaces 实现。重点：引号感知扫描器（一次扫描同时处理引号短语与 OR 边界）；父组聚合过滤；组内 decay 后跨组 max；qraw 多重集 per-group；parse_known_args。改动函数加变更三要素。

- [ ] **Step 4: selftest 全面扩展**

按 Interfaces 改 pick_suite/need/hit/打印/--testcases 五处。变更三要素。

- [ ] **Step 5: 跑回归（16）+ 全冒烟**

Run: 验证模板（通过 16/失败 0 + smoke_scores 逐位相等）+ smoke_operators exit 0。
Expected: 既有 12 原样 + 新 4 通过；分数快照不变；边界全过。

- [ ] **Step 6: Commit**

```powershell
git -C $R add scripts/mem_search.py scripts/mem_search_selftest.py tests/smoke_operators.py
git -C $R commit -m "feat: 短语/排除/OR 算子（父组过滤+双通道）+ selftest 全面扩展 + CLI 回收 -词"
```

---

### Task 4: 文档 + 项目部署 + 仓库推送 + skill 回写

**Files:**
- Modify: `$R\SKILL.md`、`$R\README.md`、`$R\assets\AGENTS.md`、`$R\assets\mem_testcases.json`
- Deploy: `$P\.workbuddy\tools\{mem_search.py,mem_search_selftest.py,mem_tags.json,mem_alias.json,mem_testcases.json}`；`$P\AGENTS.md`
- Writeback: `C:\Users\lenovo\.agents\skills\mem\{scripts\*,SKILL.md,assets\*}`

**Interfaces:**
- Consumes: T1-T3 最终脚本/用例/冒烟。
- Produces: origin/main 含全部改动+文档；项目与本地 skill 用新版；项目 selftest 16/16。

- [ ] **Step 1: 更新仓库文档**

SKILL.md：初始化步骤 1 增拷 mem_tags.json/mem_alias.json 模板；**维护段 :52 与沉淀段 :47 两处删「脚本内置表」措辞**（v2/A-M2）；新增「查询算子」节（`"短语"`/`-词`/`A OR B` 示例 + 容错 + **PS 5.1 正确引号形 `'综判 \"全量覆盖\"'`** + 排除组内语义 + CJK 子串语义 + 别名不作用于短语/排除）；mtime 自愈表述核实为真（T2 已修）。README.md：特性列表 + **:37 脱敏声明改「标签/别名全部外置 json」**（v2/A-M2）。assets/AGENTS.md：检索三条加算子示例 + json 外置。assets/mem_testcases.json：加 1 条算子占位示例。

- [ ] **Step 2: 部署项目**

拷正本脚本/selftest → `$P\.workbuddy\tools\`；`$H\mem_tags.json`/`mem_alias.json` → 同目录；`$H\mem_testcases.json`（16 用例）→ 同目录。`$P\AGENTS.md` 用 `[IO.File]::WriteAllText`（UTF-8 无 BOM）保 LF 改三处（v2/A-M1,C-M7）：**工具清单 5→7**（:10）、**selftest 注释 12→16**（:26）、**「新增专题标签走脚本内置 BUILTIN_TAGS」改 mem_tags.json**（:30）+ 检索段补算子语法。改前测编码/换行、改后回读字节。

- [ ] **Step 3: 项目验收（部署动作，允许真实库重建）**

```powershell
$env:PYTHONIOENCODING="utf-8"
python "$P\.workbuddy\tools\mem_search_selftest.py"
python "$P\.workbuddy\tools\mem_search.py" --stats
python "$P\.workbuddy\tools\mem_search.py" '综判 \"全量覆盖\"'
```
Expected: 通过 16/失败 0；stats 237 块；schema5 自动重建日志出现一次；算子查询命中 §7（综合判定）。

- [ ] **Step 4: 回写本地 skill**

拷 `$R\scripts\*`、`SKILL.md`、`assets\*` → `C:\Users\lenovo\.agents\skills\mem\`。

- [ ] **Step 5: 先提交文档（v2/A-I1 顺序修复）**

```powershell
git -C $R add SKILL.md README.md assets/AGENTS.md assets/mem_testcases.json docs/superpowers/
git -C $R commit -m "docs: 算子用法 + json 外置 + mtime 自愈表述 + spec/plan 入库"
```

- [ ] **Step 6: 合并推送（用户已授权同步）**

```powershell
git -C $R checkout main
git -C $R merge --ff-only refactor/mem-search-doclen-operators
git -C $R push origin main
git -C $R rev-parse origin/main   # 核实含文档提交
```
Expected: push 成功，origin/main 前进到文档提交。

- [ ] **Step 7: 清理夹具**

删 `$H` 临时库/拷贝（SDD 工作区由 Lead 终审后统一清）。

---

## Self-Review（Lead v2 已跑）

- Spec 覆盖：目标 1→T2、2→T1、3→T3、4→T4；mtime 修复→T2；反目标「逐位不变」由 smoke_scores 真正钉死（C-I2）。
- 三角色 Critical 全修：C1 selftest 五处（T3）、C2/C3 排除清空改合成语料（T3）、C4 短语双通道（T3）、PS 引号（T4）、OR 期望改死分支（T3）。
- 未定义域钉死：短语归组（先切组后提取）、qraw 多重集 per-group、avgdl doclen>0、父组粒度过滤、OR 容错、别名作用域、排除组内语义。
- 类型一致：parse_query list[dict]；hit files/head_not 与用例字段一致；SCHEMA 4→5 单调。
- Review Focus 8 条各有归属测试。