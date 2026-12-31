# -*- coding: utf-8 -*-
"""冒烟：分数快照 —— 纯关键词查询 top1 分数与基线逐位一致（差 < 1e-9）。

用法（拷到部署目录后运行，HERE 需有 mem_search.py / mem_testcases.json）：
  python smoke_scores.py <baseline_scores.json> <corpus_dir>
分数基线仅在 jieba=True 内成立；未装 jieba 打印提示并 exit 0（skip）。
DB_OVERRIDE 指到临时库新鲜建索引，项目语料目录零污染。
退出码：0 全过 / 1 有失败 / 2 参数问题。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：12 用例 top1 分数逐位快照断言（头号反目标护栏）
"""
import sys
import json
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import mem_search as ms  # noqa: E402


def main():
    """逐用例断言 top1 分数与基线逐位一致；只对基线内（纯关键词）用例断言，
    算子等新用例不在分数基线内则跳过（基线只钉既有纯关键词查询的分数不变性）。
    遍历全部套件（不硬编码套件键）；守卫 picked==基线条数，防跳过逻辑把护栏空心化。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 跳过不在 baseline_scores 内的用例（兼容新增算子用例）
      2026-12-31 | qwen4-max | WorkBuddy | 去硬编码套件键改遍历全部套件；补 picked==len(baseline) 守卫（少检即 FAIL）
      2026-12-31 | qwen4-max | WorkBuddy | finally 中在 TemporaryDirectory 清理前调用 ms.close_connections() 释放文件锁
    """
    if len(sys.argv) != 3:
        print("用法：python smoke_scores.py <baseline_scores.json> <corpus_dir>")
        return 2
    baseline = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    corpus = Path(sys.argv[2]).resolve()
    if not corpus.is_dir():
        print(f"语料目录不存在：{corpus}")
        return 2
    if not ms.HAVE_JIEBA:
        print("skip: 未装 jieba，分数基线仅 jieba=True 内成立")
        return 0
    cfg = json.loads((HERE / "mem_testcases.json").read_text(encoding="utf-8"))["suites"]
    cases = [c for s in cfg.values() for c in s["cases"]]  # 遍历全部套件，同 smoke_snippet 口径
    ok = fail = picked = 0
    with tempfile.TemporaryDirectory() as td:
        ms.DB_OVERRIDE = str(Path(td) / "scores.sqlite")
        try:
            ms.build(corpus, rebuild=True)  # 临时库新鲜建索引
            for c in cases:
                q = c["q"]
                if q not in baseline["scores"]:
                    continue  # 算子等新用例不在纯关键词分数基线内，跳过
                picked += 1  # 基线内用例计数：守卫用，防跳过逻辑空心化
                expect = baseline["scores"][q]
                res = ms.search(q, c.get("n", 1), None, corpus)
                got = res[0]["score"] if res else None
                if got is not None and abs(got - expect) < 1e-9:
                    ok += 1
                    print(f"[PASS] {q:<28} score={got}")
                else:
                    fail += 1
                    print(f"[FAIL] {q:<28} 期望 {expect}，实际 {got}")
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
    # 守卫：12 条基线查询必须全被检到，少检即 FAIL（防护栏空心化）
    if picked != len(baseline["scores"]):
        print(f"FAIL: 基线守卫——基线 {len(baseline['scores'])} 条仅检到 {picked} 条（用例缺失或跳过逻辑异常）")
        return 1
    print(f"分数快照：通过 {ok} / 失败 {fail}（阈值 1e-9，jieba={ms.HAVE_JIEBA}）")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
