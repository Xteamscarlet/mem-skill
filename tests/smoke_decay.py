# -*- coding: utf-8 -*-
"""冒烟：超长合并块降权 —— 泛词高频的超长标题节（多续块）必须排在精准短块之后。

stdlib 合成语料、零项目专名。拷到部署目录（与 mem_search.py 同目录）后运行：
  python smoke_decay.py
退出码：0 通过；1 失败。
基线 schema3 无 MERGE_DECAY_K：长节组以未降权 max 分霸榜 → 本测试必失败（红测）。
另含触底用例：两个续块数不同（均 ≥9）的等密长节，降权都被 max 钳到 MERGE_MIN_FACTOR=0.5，
组分数必须全等（无下限的 1/(1+k*n) 严格递减，分数必不同）。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：续块降权红测（超长泛词节 vs 精准短块排序断言）
  2026-12-31 | qwen4-max | WorkBuddy | 注释如实（340 行=8 续块 factor≈0.5102 未触底）；补真正触底 0.5 用例
  2026-12-31 | qwen4-max | WorkBuddy | 两处 TemporaryDirectory 的 finally 均先调 ms.close_connections() 释放文件锁
  2026-12-31 | qwen4-max | WorkBuddy | T1 评审 Minor#3：模块级 @修改记录 各行缩进统一为 2 空格（仅排版，零行为变化）
"""
import re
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
      正文 340 行高频重复「库存盘点」，>1800 字上限切出 8 个续块，
      factor=1/(1+0.12*8)≈0.5102（未触底，触底用例见 make_floor_corpus）；
    checklist.md —— 首节「说明」不含查询词（兜底标签无加成），
      次节标题含「盘点」（×1.6）+ 短正文高密度命中（邻近×1.12），是精准短块。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：合成降权对照语料
      2026-12-31 | qwen4-max | WorkBuddy | 注释如实：340 行实测 merged=8 / factor≈0.5102，未触底
    """
    lines = ["# 仓库笔记", "", "## 库存 盘点 流程总览", ""]
    for i in range(340):
        lines.append(f"第{i}条：库存盘点日常流水记录，仓管员按单据登记出入库台账，库存盘点报表按月汇总归档备查。")
    (d / "warehouse-notes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (d / "checklist.md").write_text(
        "# 操作清单\n\n## 说明\n本文件记录日常操作要点。\n\n"
        "## 盘点差异复核\n库存盘点差异复核：库存盘点出现差异时冻结台账，库存盘点核对出入库单据。\n",
        encoding="utf-8")


def make_floor_corpus(d: Path):
    """触底用例语料：long-a / long-b 两文件同标题同重复行（数字序号不入词项），
    满块词项密度与长度一致 → 两组未降权 max 分全等；行数不同使续块数均 ≥9 且互异
    （1/(1+0.12*n) 在 n≥9 时 <0.5，都被 max 钳到 MERGE_MIN_FACTOR=0.5）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：真正触底 MERGE_MIN_FACTOR=0.5 的合成对照语料
    """
    for name, n in (("long-a.md", 420), ("long-b.md", 620)):
        lines = ["# 仓库笔记", "", "## 库存 盘点 流程总览", ""]
        for i in range(n):
            lines.append(f"第{i}条：库存盘点日常流水记录，仓管员按单据登记出入库台账，库存盘点报表按月汇总归档备查。")
        (d / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


def check_floor() -> bool:
    """断言：两个续块数均 ≥9 且互异的等密长节组，降权后分数全等（都被钳到 0.5）。
    无下限公式严格递减，续块数不同分数必不同；全等即证明 max 下限生效。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：触底 0.5 行为断言（不同续块数同分）
    """
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        make_floor_corpus(corpus)
        ms.DB_OVERRIDE = str(Path(td) / "floor.sqlite")
        try:
            res = ms.search("库存 盘点", 5, None, corpus)
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
    groups = {}
    for r in res:
        m = re.search(r"含 (\d+) 个续块", r["heading"])
        if m and r["file"] in ("long-a.md", "long-b.md"):
            groups[r["file"]] = (int(m.group(1)), r["score"])
    if len(groups) != 2:
        print(f"FAIL[触底]: 两个长节组未都进 top（语料构造失效），实际 {groups}")
        return False
    (na, sa), (nb, sb) = groups["long-a.md"], groups["long-b.md"]
    if na < 9 or nb < 9 or na == nb:
        print(f"FAIL[触底]: 续块数需均 ≥9 且互异，实际 a={na} b={nb}（语料构造失效）")
        return False
    if sa != sb:
        print(f"FAIL[触底]: n={na} 与 n={nb} 组分数 {sa} != {sb}，未被钳到 MERGE_MIN_FACTOR={ms.MERGE_MIN_FACTOR}")
        return False
    print(f"PASS[触底]: 续块数 {na}/{nb}（均 ≥9）组分数全等 = {sa}，降权钳到 {ms.MERGE_MIN_FACTOR}")
    return True


def main():
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        make_corpus(corpus)
        ms.DB_OVERRIDE = str(Path(td) / "decay.sqlite")
        try:
            res = ms.search("库存 盘点", 5, None, corpus)
        finally:
            ms.close_connections()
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
    return 0 if check_floor() else 1


if __name__ == "__main__":
    sys.exit(main())
