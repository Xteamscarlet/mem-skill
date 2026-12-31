# -*- coding: utf-8 -*-
"""冒烟：snippet 逐字节对照 —— 新脚本 vs 项目参照脚本，纯关键词续块合并查询 top1 snippet 逐字节相等。

头号反目标「纯查询结果逐位不变」的 snippet 护栏：合并组 bodies 序须与参照一致（分数降序），
文档行序 l0 只用于短语/排除匹配聚合，不得改动 snippet 输出序。
用法（部署目录运行，HERE 需有 mem_search.py / mem_testcases.json）：
  python smoke_snippet.py <reference_mem_search.py> <corpus_dir>
退出码：0 相等 / 1 不等 / 2 参数或环境问题。需新脚本与参照脚本均 jieba=True 同状态。
参照脚本以 importlib 加载（sys.dont_write_bytecode=True 不污染），各自临时库新鲜建索引。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：fix-round1 snippet 逐字节对照（参照项目脚本，续块合并纯查询）
  2026-12-31 | qwen4-max | WorkBuddy | 补末行换行（POSIX 文本文件卫生，零行为变化）
  2026-12-31 | qwen4-max | WorkBuddy | 冻结参照无连接缓存，finally 以 getattr 防御释放其连接（有 _CONN 才逐个关闭，无则 no-op）
"""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import mem_search as ms_new  # noqa: E402


def load_ref(path: str):
    """以独立模块名加载项目参照脚本，避免与同目录新脚本冲突。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：importlib 加载参照脚本
    """
    spec = importlib.util.spec_from_file_location("mem_search_ref", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    if len(sys.argv) != 3:
        print("用法：python smoke_snippet.py <reference_mem_search.py> <corpus_dir>")
        return 2
    ref_path = Path(sys.argv[1]).resolve()
    corpus = Path(sys.argv[2]).resolve()
    if not ref_path.is_file() or not corpus.is_dir():
        print("参照脚本或语料目录不存在")
        return 2
    ms_ref = load_ref(str(ref_path))
    if not (ms_new.HAVE_JIEBA and ms_ref.HAVE_JIEBA):
        print("skip: 需新脚本与参照脚本均 jieba=True 同状态")
        return 0
    cfg = json.loads((HERE / "mem_testcases.json").read_text(encoding="utf-8"))["suites"]
    cases = [c for s in cfg.values() for c in s["cases"]]
    ok = True
    with tempfile.TemporaryDirectory() as td:
        ms_new.DB_OVERRIDE = str(Path(td) / "new.sqlite")
        ms_ref.DB_OVERRIDE = str(Path(td) / "ref.sqlite")
        try:
            ms_new.build(corpus, rebuild=True)
            ms_ref.build(corpus, rebuild=True)
            picked = 0
            for c in cases:
                q = c["q"]
                if any(t in q for t in ('"', " OR ")) or " -" in q:
                    continue  # 只比纯关键词查询
                n = c.get("n", 1)
                rn = ms_new.search(q, n, None, corpus)
                if not rn or "续块" not in rn[0]["heading"]:
                    continue  # 只比产生续块合并的查询（bodies 序才有意义）
                rr = ms_ref.search(q, n, None, corpus)
                picked += 1
                sn = rn[0]["snippet"]
                sr = rr[0]["snippet"] if rr else None
                sc_n = rn[0]["score"]
                sc_r = rr[0]["score"] if rr else None
                if sn == sr and sc_n == sc_r:
                    print(f"[PASS] {q:<24} top1 snippet 逐字节相等（{len(sn)} 字）score={sc_n}")
                else:
                    ok = False
                    print(f"[FAIL] {q:<24} snippet/分数不等\n  new={sn!r}\n  ref={sr!r}")
            if picked == 0:
                print("FAIL: 未找到产生续块合并的纯关键词查询（语料/用例失效，测试本身不可信）")
                ok = False
        finally:
            ms_new.close_connections()
            # 冻结参照无 close_connections API：getattr 防御；其连接缓存在 _CONN 中时逐个关闭（ms:506/524 曾遗留），否则 no-op
            getattr(ms_ref, "close_connections", lambda: None)()
            for _c in list(getattr(ms_ref, "_CONN", {}).values()):
                try:
                    _c.close()
                except Exception:
                    pass
            ms_new.DB_OVERRIDE = None
            ms_ref.DB_OVERRIDE = None
    print("snippet 对照冒烟：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
