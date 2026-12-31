# mem-skill

给新项目初始化「专题记忆 + BM25 稀疏检索」体系的 skill。启用后新项目自动获得：

- **项目级记忆入口**：根目录 `AGENTS.md`（硬约束 + 路由索引，会话自动注入）
- **专题记忆**：`.workbuddy/memory/*.md`，按 `##` 切块，结论即时沉淀
- **检索工具**：`.workbuddy/tools/mem_search.py` —— BM25 稀疏打分 + 结构加权（标题×1.6 / 标签×1.25 / 文件名×1.15）+ 多关键词邻近加成 + 别名扩展；可选 jieba 真分词
- **查询算子**：`"精确短语"`（跨换行/跨续块命中）、`-排除词`（CJK 去空白子串 / ASCII 词边界）、`A OR B`（多分支取最高分）；纯关键词查询行为与旧版逐位一致
- **标签/别名外置**：`mem_tags.json` / `mem_alias.json` 全部外置 json，脚本零项目专名、零内置表
- **批量取数 + 连接复用 + 归一化预计算（schema6）**：倒排词项与命中块分批 `IN` 取数消 N+1，索引库连接按路径缓存复用，建库时预计算正文小写域列供检索直接拼接；结果与逐条查询逐位一致
- **索引自愈**：schema/标签/别名指纹变更自动全量重建；专题 md 修改/新增/删除按 mtime 增量更新；索引库被外部删列时打开连接即自动重建（不再抛 `OperationalError`）
- **回归测试**：`mem_search_selftest.py` + `mem_testcases.json`，检索质量可量化

## 为什么不用语义向量

工程记忆里全是精确专名（接口名 / 字段名 / 值集编码）。稠密向量会把指向不同口径的近义词拉到几乎同一点，糊掉就是踩坑现场。本体系用「词表向量保精确 + 标签/别名补语义」，小规模语料（几百块）性价比高、可解释、可核对。

## 安装

```bash
npx skills add <owner>/mem-skill -g -y -s mem
```

技能名 `mem`（frontmatter name），显性调用：`/mem` 或直接说「用 mem 初始化项目记忆 / 把 xx 模块总结成记忆」。

在新项目里对 agent 说「用 mem 初始化项目记忆」即可；agent 会按 SKILL.md 的步骤装工具、写 AGENTS.md、建骨架、跑回归验收。

## 存量项目沉淀记忆

对旧项目说「把 xx 模块总结成记忆」→ agent 按 SKILL.md 的「模块记忆沉淀」工作流：先查旧记忆 → grep/glob 规模探测（只统计该模块源码目录、排除 node_modules/target/.git 等依赖与产物；文件 ≥30 或行数 ≥8000 才并行 subagent，小模块 inline）→ 写专题 md → 补标签 → 重建索引 + 回归验收。

## 检索原理（简）

- 切块：`##` 标题切块，单块 >1800 字符按行二次切分（「（续N）」），检索命中按父标题合并
- 打分：BM25（k1=1.5, b=0.75），查询侧保留词类权重（精确符号 > 整词 > bigram > 单字）
- 自愈：meta 表记 schema 版本 + 标签/别名指纹，变更后检索时自动全量重建；专题 md 的修改/新增/删除按 mtime 增量更新；chunk 表缺列时打开连接阶段自动重建
- 性能：连接按库路径缓存（`close_connections()` 释放，已注册 `atexit`）；倒排与块表按 `_in_chunks(…, 900)` 分批取数；schema6 建库时按「先 lower 再归一化」预计算 `body_ns/body_fl/body_low` 三列，检索时父组聚合直接拼接；重建提示文案为常量 `REBUILD_NOTICE`
- 算子：`"短语"` 父组聚合双通道匹配（去空白/单空格）；`-词` 排除（CJK 去空白子串、ASCII `\b` 词边界）；`OR` 切组跨组取 max。PowerShell 5.1 写法：`python .workbuddy/tools/mem_search.py '综判 \"全量覆盖\"'`
- 逐日日志永不入索引（流水账词频高会压过专题结论）

## 脱敏声明

本仓库脚本零项目专名：标签/别名全部外置 `mem_tags.json` / `mem_alias.json`（assets 提供空模板），脚本内无内置表；各项目按实际填写自己的 json。

## License

MIT
