---
name: mem
description: 为新项目初始化「专题记忆 + BM25 稀疏检索」体系：安装检索工具、写项目级 AGENTS.md、建记忆骨架与回归用例、首次建索引并验收。当用户要在新项目启用记忆检索、或现有项目缺 .workbuddy 记忆工具时使用。也可用于存量项目「把 xx 模块总结成记忆」的沉淀工作流。
---

# mem-skill：项目记忆体系初始化

把「专题记忆 + 可检索索引」装进一个新项目。记忆＝项目根 `AGENTS.md`（硬约束+路由，自动注入）+ `.workbuddy/memory/*.md`（专题文件，结论沉淀）+ `.workbuddy/tools/mem_search.py`（BM25 检索 + selftest 回归）。

## 适用判断

- 值得做的信号：项目长期维护、会话跨天、agent 反复进出的业务工程。
- 规模很小的一次性脚本项目用不上，直接跳过。

## 初始化步骤（按序执行）

1. **装工具**：把本 skill 目录下 `scripts/mem_search.py`、`scripts/mem_search_selftest.py` 复制到 `<项目>/.workbuddy/tools/`（无此目录则创建）；同时复制 `assets/mem_tags.json`、`assets/mem_alias.json` 模板到同目录（标签/别名全部外置 json，脚本无内置表），按项目实际填条目。
2. **写项目记忆入口**：复制 `assets/AGENTS.md` 到项目根，把占位符（`<项目名>`、`<代码目录>` 等）替换成实际值。
3. **建记忆骨架**：复制 `assets/MEMORY.md` 到 `.workbuddy/memory/`，占位段按项目实际情况增删。
4. **建回归用例**：复制 `assets/mem_testcases.json` 到 `.workbuddy/tools/`，按 `MEMORY.md` 实际标题改 3~5 条用例（query → 期望文件/标题）。
5. **建索引并验收**：
   ```bash
   python .workbuddy/tools/mem_search.py --rebuild
   python .workbuddy/tools/mem_search_selftest.py
   ```
   退出码 0 才算装完；失败就按 selftest 输出补标签/改用例，别硬过。

## 装完之后的使用规范（写进 AGENTS.md 的三条）

- **动代码 / 回答业务口径前先检索**：`python .workbuddy/tools/mem_search.py "关键词"` → 按返回的 `文件:行号` 读正文。
- **结论即时沉淀**：做完事把「定了什么口径 / 改了什么 / 为什么」写进 `MEMORY.md` 对应 `##` 段，只留结论不留流水；不再新建逐日日志（词频高会压过专题结论）。
- **检索零命中 = 记忆缺条**：明说「记忆没写下来」，别凭推测编答案。
- 改 `mem_tags.json` / `mem_alias.json` / 升级 mem_search.py 后无需手动重建——schema/指纹变更检索时自动全量重建；专题 md 的修改/新增/删除按 mtime 增量自愈更新（真实生效，非仅声明）。

## 查询算子

`mem_search.py` 支持三种查询算子（无算子的纯关键词查询行为与旧版完全一致）：

```bash
python .workbuddy/tools/mem_search.py '"两条封锁入口语义分离"'   # 短语：精确连续匹配（跨换行/跨续块也能命中）
python .workbuddy/tools/mem_search.py '质保书 -CDATA'           # 排除：剔除含 CDATA 的结果组
python .workbuddy/tools/mem_search.py '铸锭号 OR 炉号'           # OR：任一分支命中即可，跨组取最高分
python .workbuddy/tools/mem_search.py '综判 "全量覆盖"'          # 组合：关键词 + 短语过滤
```

- **PowerShell 5.1 引号**：外层单引号、内层短语用 `\"` 转义，如 `python .workbuddy/tools/mem_search.py '综判 \"全量覆盖\"'`（PS 5.1 不会剥掉 `\"`，脚本能收到真正的双引号）。bash 用外层单引号包双引号即可。
- **短语语义**：大小写不敏感，双通道匹配——去空白子串 OR 单空格扁平子串，因此跨换行、跨续块（父组聚合后）的短语都能命中；短语在父组（父块+全部续块聚合文本）上过滤。
- **排除语义**：同在父组聚合文本上判定；含 CJK 的词走**去空白子串**（「判\n定」跨行拆字也算命中排除），纯 ASCII 词走 `\b` 词边界（`-CDATA` 不会误伤 `CDATAX`）。
- **OR 语义**：按独立 `OR` 切组，各组独立打分，跨组按父组取最高分再全局 top-k；引号内的 `OR` 是字面量不切组。
- **容错**：空引号 `""`、孤立 `-`、首尾/连续 `OR` 均忽略不崩溃；小写 `or` 当普通词；词中连字符（如 `alpha-beta`）不是排除。
- **别名不作用于短语/排除**：别名展开只影响打分文本，短语与排除按字面匹配。

## 存量项目：模块记忆沉淀（用户说「总结 xx 模块记忆 / 把 xx 沉淀下来」时）

初始化只搭骨架；存量代码的记忆靠这条工作流沉淀：

1. **先查后写**：`mem_search.py "xx"` 看记忆里已有什么，已有结论就地更新，别重复建块。
2. **规模探测（决定要不要并行）**：只统计**该模块的源码目录**（用户点名模块就探那个模块的源码根，别整仓扫），grep/glob 数文件数与总行数，探索前就能测：
   - **排除依赖/产物目录**：`node_modules/`、`target/`、`build/`、`dist/`、`out/`、`bin/`、`__pycache__/`、`.git/`、`.svn/`、`.idea/`、`.workbuddy/`（含索引库）——不参与计数，否则带依赖的工程全被顶到阈值，白开 subagent
   - 文件 < 30 且行数 < 8000 → inline 探索（单上下文装得下）
   - 文件 ≥ 30 **或** 行数 ≥ 8000 → 派 subagent 按源码目录分区并行探索，每个 subagent 划独立产物目录（共享 cwd 无锁），只回传结构化结论（口径/落点/坑，带 文件:行号）
   - 中间地带（30~80 文件）→ inline 优先，探索中途发现上下文吃力再升级并行
   - 对抗式取证审查走项目自己的流水线（如有），不是这条工作流的事
3. **写专题 md**：`.workbuddy/memory/<主题>.md`，`##` 标题即问题、一事一块、结论带 文件:行号 证据、开头 `@修改记录`。
4. **补标签**：`mem_tags.json` 加一行 `{"文件名": "关键词 …"}`（标签全部外置 json，脚本无内置表）。
5. **验收**：`--rebuild` + selftest；给新专题补 2~3 条用例（query → 期望文件/标题），退出码 0 完成。

## 维护

- 新增专题 md 后，在 `mem_tags.json` 补一行 `{"文件名": "关键词 …"}`（标签全部外置 json，脚本无内置表；不补也有文件名+首标题兜底）。
- 定期 `--stats` 看块数膨胀，专题拆得太碎就归档（移出 memory 目录即退出索引）。
- 想要口语别名（「综判」→ 真实专名），在 `mem_alias.json` 加 `"口语": ["真实词1", "真实词2"]`。
- 检索质量不够时先补记忆与标签，再考虑调权重；调权重必须跑 selftest 对比。
