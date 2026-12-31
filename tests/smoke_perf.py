# -*- coding: utf-8 -*-
"""冒烟：性能守卫 —— 新鲜临时库建索引后，N=200 次混合查询的 p50 须 ≤ 40ms（宽松机器守卫）。

用法（从 $H 运行，HERE 需有 mem_search.py / mem_testcases.json）：
  python smoke_perf.py <corpus_dir>
流程：临时库（DB_OVERRIDE → %TEMP% 下临时文件）新鲜建索引 → 预热（不计时）→
      从 mem_testcases.json 全部套件取 q 循环组成 N=200 混合查询 → 打印 avg/p50/p95/max/qps 与语料块数。
退出码：0 p50 ≤ 40ms / 1 超阈或语料异常 / 2 参数或环境问题。
合成语料、零专名；finally 中先 close_connections 再退出 TemporaryDirectory（Windows 文件锁纪律）。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：性能守卫冒烟（N=200 混合查询，p50≤40ms 宽松阈值；400 次严格基准另行实测）
"""
import contextlib
import io
import json
import math
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import mem_search as ms  # noqa: E402

N_QUERY = 200
P50_LIMIT_MS = 40.0
WARMUP = 10


def percentile(sorted_vals, p: float) -> float:
    """线性插值百分位（sorted_vals 已升序，p∈[0,100]）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：百分位辅助
    """
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * p / 100.0
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def load_queries() -> list:
    """从 HERE/mem_testcases.json 全部套件取 q（按套件/用例顺序，不去重——混合口径与基准一致）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：混合查询集加载（遍历全部套件，不硬编码套件键）
    """
    cfg = json.loads((HERE / "mem_testcases.json").read_text(encoding="utf-8"))["suites"]
    return [c["q"] for s in cfg.values() for c in s["cases"] if isinstance(c.get("q"), str) and c["q"].strip()]


def main():
    """新鲜建索引 → 预热 → N=200 混合查询计时 → 打印统计量并按 p50 阈值返回退出码。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：性能守卫主流程（临时库、finally 先 close_connections）
    """
    if len(sys.argv) != 2:
        print("用法：python smoke_perf.py <corpus_dir>")
        return 2
    corpus = Path(sys.argv[1]).resolve()
    if not corpus.is_dir():
        print(f"语料目录不存在：{corpus}")
        return 2
    tc_file = HERE / "mem_testcases.json"
    if not tc_file.is_file():
        print(f"缺少用例文件：{tc_file}（需从含 mem_testcases.json 的目录运行）")
        return 2
    queries = load_queries()
    if not queries:
        print(f"用例文件无可用查询：{tc_file}")
        return 2
    plan = [queries[i % len(queries)] for i in range(N_QUERY)]

    with tempfile.TemporaryDirectory() as td:
        ms.DB_OVERRIDE = str(Path(td) / "perf.sqlite")
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                t_build0 = time.perf_counter()
                ms.build(corpus, rebuild=True)  # 临时库新鲜建索引
                build_ms = (time.perf_counter() - t_build0) * 1000.0
            conn = ms.connect(corpus)
            n_chunks = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]
            n_posting = conn.execute("SELECT COUNT(*) FROM posting").fetchone()[0]
            if n_chunks == 0:
                print(f"FAIL: 语料无块（{corpus}）")
                return 1
            # 预热：让缓存连接、jieba 词典、增量自检都进入稳态后再计时
            with contextlib.redirect_stdout(buf):
                for i in range(WARMUP):
                    ms.search(queries[i % len(queries)], 5, None, corpus)
            times = []
            hits = 0
            for q in plan:
                t0 = time.perf_counter()
                res = ms.search(q, 5, None, corpus)
                times.append((time.perf_counter() - t0) * 1000.0)
                hits += len(res)
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None

    s = sorted(times)
    total_s = sum(times) / 1000.0
    avg = sum(times) / len(times)
    p50 = percentile(s, 50)
    p95 = percentile(s, 95)
    mx = s[-1]
    qps = len(times) / total_s if total_s > 0 else 0.0
    print(f"jieba={ms.HAVE_JIEBA}  schema_version={ms.SCHEMA_VERSION}  语料块数={n_chunks}  倒排条数={n_posting}  "
          f"查询词种类={len(queries)}  建库耗时={build_ms:.1f}ms")
    print(f"N={len(times)} 混合查询：avg={avg:.2f}ms  p50={p50:.2f}ms  p95={p95:.2f}ms  max={mx:.2f}ms  "
          f"qps={qps:.1f}  累计命中={hits}")
    if hits == 0:
        print("FAIL: 全部查询无命中（语料或用例失效）")
        return 1
    if p50 <= P50_LIMIT_MS:
        print(f"PASS: p50={p50:.2f}ms <= {P50_LIMIT_MS:.0f}ms")
        return 0
    print(f"FAIL: p50={p50:.2f}ms > {P50_LIMIT_MS:.0f}ms")
    return 1


if __name__ == "__main__":
    sys.exit(main())
