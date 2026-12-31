# <项目名> 项目记忆（项目级）

> 会话首个请求时自动注入。**本文件＝硬约束 + 路由索引；业务细节一律查专题文件**（都在 `.workbuddy/memory/`）。

## 工作区结构

- 代码在 `<代码目录>`（`<Git / SVN / 无版本管理>`）。
- 项目级记忆在 `.workbuddy/memory/`。
- 记忆工具：`.workbuddy/tools/mem_search.py`（检索）、`mem_search_selftest.py`（回归）。

## 记忆检索（MUST — 动代码 / 回答业务口径前先跑）

```bash
python .workbuddy/tools/mem_search.py "关键词1 关键词2"   # top5：输出 文件:起止行 + 片段
python .workbuddy/tools/mem_search.py "关键词" -k 3        # 指定条数
python .workbuddy/tools/mem_search.py "关键词" --file 文件名  # 限定文件
python .workbuddy/tools/mem_search.py '"精确短语"'          # 短语算子：连续匹配（跨换行/跨续块可命中）
python .workbuddy/tools/mem_search.py "关键词 -排除词"       # 排除算子：剔除含该词的结果组
python .workbuddy/tools/mem_search.py "词A OR 词B"          # OR 算子：任一分支命中，跨组取最高分
python .workbuddy/tools/mem_search.py --stats              # 看索引块数
python .workbuddy/tools/mem_search_selftest.py             # 回归验收
```

- 算子细则：短语/排除在父组（父块+续块聚合）上按字面判定，别名展开只作用打分；CJK 排除走去空白子串、纯 ASCII 走词边界；PowerShell 5.1 内层引号写 `\"`（如 `'关键词 \"精确短语\"'`）。
- 标签/别名全部外置：同目录 `mem_tags.json`（`{"文件名": "关键词 …"}`）与 `mem_alias.json`（`{"口语": ["真实词1", "真实词2"]}`），脚本无内置表，改完检索时自动重建。

- 索引＝`.workbuddy/memory/*.md` 按 `##` 切块，库在 `.workbuddy/memory/.mem_index.sqlite`（可删，`--rebuild` 重建）。
- 检索＝**BM25 稀疏打分 + 结构加成（标题×1.6 / 标签×1.25 / 文件名×1.15）+ 多关键词邻近加成 + 别名扩展**；装了 jieba 用真分词（没装回退 bigram）。**故意不用稠密语义向量**：记忆里全是精确专名（接口名/字段名/值集编码），语义向量会把不同口径的近义词糊到一起。
- **自愈**：改 `mem_tags.json`/`mem_alias.json` 或升级 mem_search.py 后，检索时按 schema/指纹自动全量重建；专题 md 改动按 mtime 增量更新，无需手动 --rebuild。
- **性能实现（不影响使用口径）**：索引库连接按路径缓存（`close_connections()` 释放，进程退出自动关闭），倒排与块表分批取数；schema6 建库时预计算正文小写域列（先 lower 再归一化），检索直接拼接。索引库被外部删列时打开连接即提示并自动重建；手工改过 meta 或库文件仍建议 `--rebuild`。
- **续块合并**：超长块切出的「（续N）」命中按父标题合并成一条（结果标注「含 N 个续块」）。
- 检索零命中 ≈ **记忆缺条**：此时在回复里明说「记忆缺条」，别硬编答案。

## 写入规范（MUST）

- **结论即时沉淀**：做完事把「定了什么口径 / 改了什么 / 为什么」写进 `MEMORY.md` 对应 `##` 段，只留结论与理由；**不写逐日日志**（流水账词频高会压过专题结论）。
- **标题即问题**：`## <业务问题>` 一行说清这块讲什么；一事一块，别在一个块里塞三个主题。
- **事实变更原地更新**并补 `@修改记录`（日期 | 模型 | Agent | 说明），避免新旧口径并存。
- 定期 `--stats` 看块数膨胀，专题拆得太碎就归档（移出 memory 目录即退出索引）。

## 变更三要素（MUST）

改动函数时，函数级注解除中文注释外必须补三项，用 ` | ` 分隔，可 grep：

```
@修改记录
  YYYY-MM-DD | <当次真实模型名> | <当次实际运行的 agent 名> | 本次改了什么
```

- 日期＝当次实际日期；模型＝当次真实使用的模型名；Agent＝当次实际运行的 agent 名。
- 同一函数多次修改**追加新行，不覆盖历史**。
