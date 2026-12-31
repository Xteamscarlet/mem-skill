# -*- coding: utf-8 -*-
"""冒烟：可移植性 —— 脚本零项目专名：内置标签/别名表必须为空或不存在，
通用合成语料（无 json 配套）检索非空且不报错。

stdlib 合成语料。拷到部署目录（与 mem_search.py 同目录）后运行：
  python smoke_portability.py
退出码：0 通过；1 失败。基线（内置表已空）应绿，属护栏测试。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：可移植性护栏冒烟（内置表空断言 + 通用语料检索）
  2026-12-31 | qwen4-max | WorkBuddy | finally 中在 TemporaryDirectory 清理前调用 ms.close_connections() 释放文件锁
  2026-12-31 | qwen4-max | WorkBuddy | T1 评审 Minor#3：模块级 @修改记录 各行缩进统一为 2 空格（仅排版，零行为变化）
"""
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import mem_search as ms  # noqa: E402


def make_corpus(d: Path):
    """两份通用 md，不含任何项目专名，也不放 mem_tags/mem_alias json。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：合成通用语料
    """
    (d / "alpha-notes.md").write_text(
        "# Alpha\n\n## 部署步骤\n先备份配置，再滚动重启服务，最后核对健康检查。\n", encoding="utf-8")
    (d / "beta-notes.md").write_text(
        "# Beta\n\n## 回滚约定\n回滚前确认版本号，回滚后重跑健康检查。\n", encoding="utf-8")


def main():
    if hasattr(ms, "BUILTIN_TAGS") and ms.BUILTIN_TAGS != {}:
        print(f"FAIL: BUILTIN_TAGS 非空（{len(ms.BUILTIN_TAGS)} 条），脚本含项目专名")
        return 1
    if hasattr(ms, "BUILTIN_ALIAS") and ms.BUILTIN_ALIAS != {}:
        print(f"FAIL: BUILTIN_ALIAS 非空（{len(ms.BUILTIN_ALIAS)} 条），脚本含项目专名")
        return 1
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        make_corpus(corpus)
        ms.DB_OVERRIDE = str(Path(td) / "port.sqlite")
        try:
            res = ms.search("健康检查", 5, None, corpus)
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
    if not res:
        print("FAIL: 通用语料检索无命中")
        return 1
    print(f"PASS: 内置表为空/不存在，通用语料检索命中 {len(res)} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
