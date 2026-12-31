# -*- coding: utf-8 -*-
"""冒烟：超长合并块降权 —— 泛词高频的超长标题节（多续块）必须排在精准短块之后。

stdlib 合成语料、零项目专名。拷到部署目录（与 mem_search.py 同目录）后运行：
  python smoke_decay.py
退出码：0 通过；1 失败。
基线 schema3 无 MERGE_DECAY_K：长节组以未降权 max 分霸榜 → 本测试必失败（红测）。
@修改记录
  2026-12-31 | qwen4-max | DSH | 新建：续块降权红测（超长泛词节 vs 精准短块排序断言）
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
    """构造两份 md：
    warehouse-notes.md —— 首标题含查询泛词（标题×1.6 + 兜底标签×1.25），
      正文 340 行高频重复「库存盘点」，>1800 字上限切出 ≥9 个续块，降权应触底 0.5；
    checklist.md —— 首节「说明」不含查询词（兜底标签无加成），
      次节标题含「盘点」（×1.6）+ 短正文高密度命中（邻近×1.12），是精准短块。
    @修改记录
      2026-12-31 | qwen4-max | DSH | 新建：合成降权对照语料
    """
    lines = ["# 仓库笔记", "", "## 库存 盘点 流程总览", ""]
    for i in range(340):
        lines.append(f"第{i}条：库存盘点日常流水记录，仓管员按单据登记出入库台账，库存盘点报表按月汇总归档备查。")
    (d / "warehouse-notes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (d / "checklist.md").write_text(
        "# 操作清单\n\n## 说明\n本文件记录日常操作要点。\n\n"
        "## 盘点差异复核\n库存盘点差异复核：库存盘点出现差异时冻结台账，库存盘点核对出入库单据。\n",
        encoding="utf-8")


def main():
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        make_corpus(corpus)
        ms.DB_OVERRIDE = str(Path(td) / "decay.sqlite")
        try:
            res = ms.search("库存 盘点", 5, None, corpus)
        finally:
            ms.DB_OVERRIDE = None
    for r in res:
        print(f"  {r['score']:.4f}  {r['file']}  {r['heading']}")
    if not res:
        print("FAIL: 检索无命中")
        return 1
    merged = [r for r in res if r["file"] == "warehouse-notes.md" and "续块" in r["heading"]]
    if not merged:
        print("FAIL: 长节未触发多续块合并（语料构造失效，测试本身不可信）")
        return 1
    if res[0]["file"] != "checklist.md":
        print(f"FAIL: 降权后精准短块未排第一，top1={res[0]['file']}（长节组 {merged[0]['score']:.4f} 霸榜）")
        return 1
    print("PASS: 续块降权后精准短块排第一")
    return 0


if __name__ == "__main__":
    sys.exit(main())