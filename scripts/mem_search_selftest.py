# -*- coding: utf-8 -*-
"""
记忆检索回归测试 —— 跑 mem_testcases.json 里的用例，判定 top-n 是否命中期望的 文件/标题。

用法：
  python mem_search_selftest.py                       # 自动选套（按 marker 文件是否存在）
  python mem_search_selftest.py --suite your_project
  python mem_search_selftest.py --mem D:/yourproj/.workbuddy/memory
  python mem_search_selftest.py --rebuild             # 先重建索引再测
  python mem_search_selftest.py --show-all            # 连 PASS 的返回也打印

退出码：0 全部通过（known_fail 不计）；1 有失败；2 环境/套件问题。

@修改记录
  2026-11-16 | DeepSeek-V4.1-Flash | WorkBuddy | 新建：用例驱动回归，支持 known_fail 与多项目套件
  2026-11-16 | DeepSeek-V4.1-Flash | WorkBuddy | 去掉 --include-logs 透传（开关已砍）
  2026-12-31 | qwen4-max | WorkBuddy | 兼容 files/head_not 用例（pick_suite/need/hit/打印 .get 兜底）；--testcases 贯穿
"""

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import mem_search as ms  # noqa: E402


def pick_suite(mem_dir: Path, want=None, testcases=None):
    """按 marker 文件命中数选套件；同分优先 want。testcases 指定用例文件路径（默认同目录）。
    文件集合取 c.get("file")+c.get("files",[]) 并集滤 None（兼容 files-only 用例）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 文件集合改 file/files 并集滤 None；--testcases 路径贯穿
    """
    tc_path = Path(testcases) if testcases else HERE / "mem_testcases.json"
    cfg = json.loads(tc_path.read_text(encoding="utf-8"))["suites"]
    if want and want != "auto":
        if want not in cfg:
            sys.exit(f"套件不存在：{want}，可选 {list(cfg)}")
        return want, cfg[want]
    scored = []
    for name, s in cfg.items():
        if (mem_dir / s["marker"]).exists():
            files = {f for c in s["cases"]
                     for f in ([c.get("file")] + c.get("files", [])) if f}
            scored.append((sum(1 for p in mem_dir.glob("*.md") if p.name in files), name))
    if not scored:
        sys.exit("无法识别项目：marker 文件都不存在，请用 --suite 显式指定")
    scored.sort(reverse=True)
    return scored[0][1], cfg[scored[0][1]]


def hit(res, case):
    """top-n 命中判定：file 精确等或 files 命中其一；head 为标题须含子串；
    head_not 全称——所有 top-n 标题都不含该子串才成立。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 支持 files（命中其一）与 head_not（全称：所有 top-n 都不含）
    """
    top = res[: case.get("n", 1)]
    hn = case.get("head_not")
    if hn and any(hn.lower() in r["heading"].lower() for r in top):
        return None
    files = case.get("files")
    f = case.get("file")
    for r in top:
        if files is not None:
            if r["file"] not in files:
                continue
        elif f is not None:
            if r["file"] != f:
                continue
        if not case.get("head") or case["head"].lower() in r["heading"].lower():
            return r
    return None


def main():
    """跑用例回归：--testcases 指定用例文件，兼容 file/files/head/head_not。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | need 改 file/files 并集；打印 .get 兜底；--testcases 贯穿 pick_suite
      2026-12-31 | qwen4-max | WorkBuddy | 主流程与查询循环包 try/finally，退出前调用 ms.close_connections() 释放库锁
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--mem", default=None)
    ap.add_argument("--suite", default="auto")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--db", default=None, help="索引库路径（试跑他项目时用临时库，zero-pollution）")
    ap.add_argument("--show-all", action="store_true")
    ap.add_argument("--testcases", default=None, help="用例文件路径，默认同目录 mem_testcases.json")
    a = ap.parse_args()

    ms.DB_OVERRIDE = a.db
    try:
        mem_dir = ms.find_mem_dir(a.mem)
        suite, cfg = pick_suite(mem_dir, a.suite, a.testcases)
        if a.rebuild:
            ms.build(mem_dir, rebuild=True)

        cases = cfg["cases"]
        need = {f for c in cases for f in ([c.get("file")] + c.get("files", [])) if f}
        missing = sorted(f for f in need if not (mem_dir / f).exists())
        if missing:
            print(f"⚠️ 套件 {suite} 引用的文件不存在：{missing}（相关用例会失败）")

        print(f"套件 {suite}  目录 {mem_dir}\n" + "-" * 78)
        t0 = time.time()
        ok = fail = known = 0
        fails = []
        for c in cases:
            exp_file = c.get("file") or "/".join(c.get("files", []))
            exp_head = c.get("head") or (f"不含{c['head_not']}" if c.get("head_not") else "")
            res = ms.search(c["q"], c.get("n", 1), c.get("file") if c.get("strict_file") else None, mem_dir)
            got = hit(res, c)
            top = res[0] if res else None
            brief = (f"{top['file']}:{top['l0']} {top['heading'][:26]} ({top['score']:.3f})"
                     if top else "无命中")
            if got:
                if c.get("known_fail"):
                    known += 1
                    print(f"[已知失败但命中] {c['q']}  ->  {got['file']}:{got['l0']} {got['heading'][:26]}")
                else:
                    ok += 1
                    print(f"[PASS {c.get('n',1)}] {c['q']:<28} -> {got['file']}:{got['l0']} {got['heading'][:30]}")
            else:
                if c.get("known_fail"):
                    known += 1
                    print(f"[已知失败] {c['q']:<28} -> 期望 {exp_file}/{exp_head}，实际 {brief}")
                else:
                    fail += 1
                    fails.append((c, top))
                    print(f"[FAIL] {c['q']:<28} -> 期望 {exp_file}/{exp_head}，实际 {brief}")
            if a.show_all and got:
                print(f"        片段：{got['snippet'][:150]}")

        total = ok + fail
        rate = (ok / total * 100) if total else 0.0
        print("-" * 78)
        print(f"结论：通过 {ok} / 失败 {fail} / 已知缺条 {known}   准确率 {rate:.1f}%   耗时 {time.time()-t0:.2f}s")
        if fails:
            print("\n失败明细（含实际 top 返回，便于调权重或补记忆）：")
            for c, top in fails:
                exp_file = c.get("file") or "/".join(c.get("files", []))
                exp_head = c.get("head") or (f"不含{c['head_not']}" if c.get("head_not") else "")
                print(f"  · 「{c['q']}」期望 {exp_file} / 标题含「{exp_head}」")
                print(f"    实际 top1：{top['file'] if top else '无'} / {top['heading'] if top else ''}")
        return 1 if fail else 0
    finally:
        ms.close_connections()


if __name__ == "__main__":
    sys.exit(main())
