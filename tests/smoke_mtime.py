# -*- coding: utf-8 -*-
"""冒烟：mtime 增量自愈 —— md 编辑/新增/删除后不手动重建，search 自动增量更新。

stdlib 合成语料、零项目专名。拷到部署目录（与 mem_search.py 同目录）后运行：
  python smoke_mtime.py
退出码：0 通过；1 失败。
基线：search 只查 schema/指纹，mtime 增量是死代码 → 编辑用例必失败（红测）。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：mtime 增量自愈红测（编辑/新增/删除三分支）
  2026-12-31 | qwen4-max | WorkBuddy | finally 中在 TemporaryDirectory 清理前调用 ms.close_connections() 释放文件锁
  2026-12-31 | qwen4-max | WorkBuddy | T1 评审 Minor#3：模块级 @修改记录 各行缩进统一为 2 空格（仅排版，零行为变化）
"""
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import mem_search as ms  # noqa: E402


def make_corpus(d: Path):
    """两份通用 md，不含任何项目专名。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：合成增量自愈语料
    """
    (d / "alpha-notes.md").write_text(
        "# Alpha\n\n## 部署步骤\n先备份配置，再滚动重启服务。\n", encoding="utf-8")
    (d / "beta-notes.md").write_text(
        "# Beta\n\n## 回滚约定\n回滚前确认版本号。\n", encoding="utf-8")


def bump_mtime(p: Path, delta=10.0):
    """把 mtime 前移 delta 秒（远超 build 的 <1s 容差），模拟编辑落盘。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：mtime bump 工具
    """
    st = p.stat()
    os.utime(p, (st.st_atime, st.st_mtime + delta))


def main():
    ok = True
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        make_corpus(corpus)
        ms.DB_OVERRIDE = str(Path(td) / "mtime.sqlite")
        try:
            ms.build(corpus, rebuild=True)
            # 1) 编辑：加入新词 zzzqq 并 bump mtime，不重建直接查
            alpha = corpus / "alpha-notes.md"
            alpha.write_text(
                alpha.read_text(encoding="utf-8") + "\n## 新词节\nzzzqq 全新条目。\n",
                encoding="utf-8")
            bump_mtime(alpha)
            res = ms.search("zzzqq", 5, None, corpus)
            if res and any(r["file"] == "alpha-notes.md" for r in res):
                print("PASS[编辑]: 不重建即查到新词 zzzqq")
            else:
                print(f"FAIL[编辑]: search('zzzqq') 未命中 alpha-notes.md（mtime 增量死代码），实际 {res}")
                ok = False
            # 2) 新增：新文件 gamma-notes.md 含新词 yyypp，不重建直接查
            (corpus / "gamma-notes.md").write_text(
                "# Gamma\n\n## 新增文件\nyyypp 新增专题。\n", encoding="utf-8")
            res = ms.search("yyypp", 5, None, corpus)
            if res and any(r["file"] == "gamma-notes.md" for r in res):
                print("PASS[新增]: 不重建即查到新文件新词 yyypp")
            else:
                print(f"FAIL[新增]: search('yyypp') 未命中 gamma-notes.md，实际 {res}")
                ok = False
            # 3) 删除：删掉 beta-notes.md 后，其独占词「版本号」不应再命中它
            (corpus / "beta-notes.md").unlink()
            res = ms.search("版本号", 5, None, corpus)
            if any(r["file"] == "beta-notes.md" for r in res):
                print(f"FAIL[删除]: 已删除文件仍被命中，实际 {res}")
                ok = False
            else:
                print("PASS[删除]: 已删除文件的块不再命中")
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
    print("mtime 增量自愈冒烟：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
