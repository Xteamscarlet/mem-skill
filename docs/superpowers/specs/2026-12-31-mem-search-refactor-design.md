# mem_search 重构设计（doclen 落表 / 标签别名外置 / 短语布尔算子）

> 状态：用户已批准（2026-12-31 对话）。批准范围＝下述三项 + 仓库同步；明确暂不迁移 Elasticsearch。
> 执行口径：用户选定「完整流水线」（项目 qa-multi-agent-discipline §9）。

## 意图与为什么

项目记忆检索引擎 `mem_search.py` 当前健康（zhxy_mes 回归 12/12，237 块 / 约 8.9 万倒排，随 jieba 状态变化），但有三处可量化的改进点，且 GitHub 仓库 `Xteamscarlet/mem-skill` 的脚本基线（schema 3）落后于项目侧（schema 4）。本次把三项改进做进脚本，修复 mtime 增量死代码，并把仓库对齐到「项目当前 + 改进」，让仓库成为可移植正本。

> v2（2026-12-31）：经 review-A/B/C 三角色对抗审查 + Lead 复跑核实后修订。关键修订：短语双通道归一 + 父组粒度过滤、解析先切组后提取、qraw 多重集 per-group、avgdl 保旧域、mtime 增量修复、selftest 五处兼容、分数快照断言、OR 用例改死分支。详见计划 v2 与 ledger Rulings。

## 目标

1. **doclen 落表**：建索引时把每块词频和 `doclen` 写进 `chunk` 表；查询时直接读，消掉每次查询对全部倒排行做 `SUM(tf) GROUP BY cid` 的聚合。
2. **标签/别名外置**：脚本不再内置任何项目专名（删除 `BUILTIN_TAGS`/`BUILTIN_ALIAS`），全部从脚本同目录 `mem_tags.json` / `mem_alias.json` 读取；脚本真正可移植。zhxy_mes 专名沉到项目侧 json，行为不变。
3. **短语/布尔算子**：查询支持 `"短语"`（必须连续出现，过滤）、`-词`（排除）、`A OR B`（组间取 max）。纯关键词查询行为与打分完全不变。
4. **仓库同步**：仓库脚本对齐项目当前（含 12/31 续块降权）+ 上述三项；更新 SKILL.md / README / assets 模板；推送 main；回写本地已安装 skill 与项目部署。

## 非目标

- 不迁移 Elasticsearch / 不引入任何服务进程 / 不加稠密向量（刻意保留稀疏-only，防同码反义糊化）。
- 不改 BM25 参数与结构加成权重（k1/b、标题 1.6、标签 1.25、文件名 1.15、邻近 1.12、续块降权 0.12/下限 0.5 全部照旧）。
- 不重构 selftest 框架主体，仅小幅扩展用例判定与 `--testcases` 入口。

## 反目标（做了就算失败）

- 纯关键词查询的结果或分数发生任何变化（既有 12 用例必须原样通过，分数逐位一致）。
- 破坏自愈：schema/指纹变更自动全量重建、md mtime 增量、逐日日志永不入索引，三者必须保留。
- 在脚本里留下任何 zhxy_mes 专名。

## 约束

- Python 3.12；零硬依赖（jieba 可选）；单文件可移植。
- 源文件 UTF-8 无 BOM + LF（跟随既有格式）。
- 每个改动的函数加中文注释 + 变更三要素：`2026-12-31 | qwen4-max | WorkBuddy`（追加，不覆盖历史）。
- shell 按 PowerShell 5.1 语法；中文输出设 `PYTHONIOENCODING=utf-8`。
- 索引库可删可重建；测试用 `--db` 临时库零污染。

## 已定的技术决策

- **schema 版本**：T1 外置后维持 "4"（与项目续块降权版一致）；T2 doclen 升 "5"。指纹改为「schema + 两个 json 文件字节」，删除内置表 repr 项。
- **doclen 迁移**：`CREATE TABLE IF NOT EXISTS` 不会给旧表加列 → `build(rebuild=True)` 先 `DROP TABLE IF EXISTS chunk/posting/manifest` 再 `init_schema`；meta 表保留。schema 升 5 触发 `maybe_rebuild` 自动走这条路径。
- **doclen 定义**：`sum(terms_of(body + "\n" + heading).values())`，与旧 `SUM(tf)` 逐块相等（断言全等）。**avgdl 仅统计 doclen>0 的块**，保持旧「有倒排的块」统计域，零词块语料分数不变（v2/C-I3）。
- **mtime 增量修复**（v2/C-I4，既有死代码）：基线所有 build 调用均 rebuild=True，md 编辑后检索不更新。T2 在 search 增加 manifest mtime 与磁盘比对，有变化触发 `build(rebuild=False)`，真正落实文档声称的 mtime 自愈。
- **短语匹配域**（v2/B-C4,I4,C-I8）：在 **(file,父标题) 聚合续块**后的 `heading+所有 body` 上匹配，**双通道归一**：`re.sub(r"\s+","",text)` 去全部空白子串 OR `re.sub(r"\s+"," ")` 单空格扁平子串，大小写不敏感。解决无空格 CJK 短语跨换行/跨续块失配。短语内容喂 BM25 打分（空格连接），匹配本身不做别名展开。
- **排除匹配**：含任一 CJK 的 token 走去空白子串通道；纯 ASCII 用词边界正则 `\b<re.escape>\b`（防 `-add` 误排 `address`）。排除在父组粒度生效、**组内语义**（`A -x OR B` 的 B 组可救回含 x 块）；排除词不做别名展开（v2/B-M1,M3,C-M1）。
- **OR 语义与解析顺序**（v2/C-I5,I6,B-I5,I7）：**先**引号感知按 `\s+OR\s+` 切组（引号内 OR 字面量），**再**在每组内提取短语/排除（短语归属其所在组）。每组独立打分，**结构/邻近加成用每组自己的 qraw（list 推导，多重集不去重）**；组内续块合并+降权后，跨组按父组 key 取 max，再全局 top-k。snippet 用跨组 qraw 拼接。空组/纯 OR 组丢弃，首尾连续 OR 忽略，小写 or 走 plain（文档写明）。
- **解析容错**：空短语 `""` 忽略；未闭合引号整体并入 plain 仍参与 OR 切组；孤立/尾随 `-` 忽略；词中连字符（`qa-domain-pitfalls`）不算排除（仅 token 首位 `-`）；无算子输入 → 单组且 `text==原 q`（原样透传，不规范化空白）。
- **CLI**（v2/B-I2）：`main()` 用 `parse_known_args`，未知 `-词` 回收进 query，避免 argparse 把 `-CDATA` 当未知选项 exit 2。
- **分数不变性验证**（v2/C-I2）：`tests/smoke_scores.py` 对 Lead 采集的 `baseline_scores.json`（jieba=True 新鲜建库）逐用例断言 top1 分数差 <1e-9；仅同 jieba 状态内成立。
- **selftest 扩展**（v2/A-B-C-C1,B-I6,C-M6）：`pick_suite`:46、`main`:79、失败打印:104/108/119 五处改 `.get` 兼容 `files`；`hit()` 支持 `files`（命中其一）与 `head_not`（**全称：所有 top-n 都不含**）；`--testcases PATH` 贯穿 pick_suite 与 main。
- **部署/同步**：仓库为可移植正本（builtins 删除、assets 给 `{}` 模板、tests 全合成语料）；项目侧 json 承载 zhxy_mes 专名（**12 标签/15 别名，逐键字节级转写**）；本地已安装 skill 回写仓库新版；文档先提交再 ff-merge 推送（v2/A-I1）。

## 留给实现者

- 具体函数体、parse_query 的扫描实现、测试夹具内容（计划已钉死签名、断言与命令）。
- 新增回归用例的精确 q/file/head（计划已给初值，实现时按语料核实，偏差走 fix loop）。

## 变更三要素口径

所有改动函数注解追加：`2026-12-31 | qwen4-max | WorkBuddy | <一句话>`。
