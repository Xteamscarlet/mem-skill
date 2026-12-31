# -*- coding: utf-8 -*-
"""冒烟：算子结果逐位对照 —— 新脚本 vs 参照脚本，全结果列表逐位/逐字节相等。

覆盖：
 1) corpus_dir 对应套件里的全部算子查询（含引号短语 / 排除 / OR），全结果列表
    (score, file, heading, l0, l1, snippet) 逐位/逐字节相等；
 2) 合成语料里的算子等价形（引号短语 / 词+短语 / 排除 / OR）＋ OR 同分 tie 查询；
 3) 未定义域行为一致：k=0→[]、空查询→[]、--file 无命中→[]、纯排除组→[]。

用法（部署目录运行，HERE 需有 mem_search.py / mem_testcases.json）：
  python smoke_operator_parity.py <reference_mem_search.py> <corpus_dir>
退出码：0 全等 / 1 不等 / 2 参数或环境问题。
参照脚本以 importlib 加载（sys.dont_write_bytecode=True 不污染），各自临时库新鲜建索引。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：算子全结果逐位对照 + OR 同分 tie + 未定义域行为守卫（T1 回归锚）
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
    """以独立模块名加载参照脚本，避免与同目录新脚本冲突。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：importlib 加载参照脚本
    """
    spec = importlib.util.spec_from_file_location("mem_search_ref", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pick_operator_cases(corpus: Path):
    """从 HERE/mem_testcases.json 自动匹配 corpus_dir 对应套件，抽取算子查询（零专名硬编码）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：按 marker/file 命中数匹配套件并抽取算子查询
    """
    tc_file = HERE / "mem_testcases.json"
    if not tc_file.is_file():
        return None, []
    cfg = json.loads(tc_file.read_text(encoding="utf-8"))["suites"]
    scored = []
    for name, s in cfg.items():
        if (corpus / s["marker"]).exists():
            files = {f for c in s["cases"]
                     for f in ([c.get("file")] + c.get("files", [])) if f}
            scored.append((sum(1 for p in corpus.glob("*.md") if p.name in files), name))
    if not scored:
        return None, []
    scored.sort(reverse=True)
    suite = scored[0][1]
    cases = cfg[suite]["cases"]
    op_cases = [c for c in cases if any(tok in c["q"] for tok in ('"', " OR ", " -"))]
    return suite, op_cases


def make_synthetic_corpus(d: Path):
    """零项目专名合成语料：覆盖短语/词+短语/排除/OR 等价形 + 严格同分 tie 对。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：合成算子与 OR 同分 tie 对照语料
    """
    (d / "spec-guide.md").write_text(
        "# 规范指南\n\n"
        "## 入口规则说明\n两条入口规则语义分离，入库前须确认。\n\n"
        "## 批量覆盖口径\n批量覆盖写入前执行查重，避免遗漏。\n\n"
        "## 模板基础\n导出模板使用标准字段定义。\n\n"
        "## 模板内部\n导出模板需剔除内部标记，保持输出整洁。\n\n"
        "## 炉号跟踪记录\n炉号编码与检验结果关联存储。\n",
        encoding="utf-8")
    (d / "tie-a.md").write_text(
        "# 同分说明\n\n"
        "## 节点甲\n共享词项 tokenx 共同内容样例。\n",
        encoding="utf-8")
    (d / "tie-b.md").write_text(
        "# 同分说明\n\n"
        "## 节点乙\n共享词项 tokeny 共同内容样例。\n",
        encoding="utf-8")


def rows_tuple(res):
    """提取全结果列表的 (score, file, heading, l0, l1, snippet) 供逐位/逐字节比对。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：结果列表投影辅助
    """
    return [(r["score"], r["file"], r["heading"], r["l0"], r["l1"], r["snippet"]) for r in res]


def compare_search(label: str, q: str, k: int, only_file, corpus: Path, ms_ref, require_nonempty=False):
    """比对新脚本与参照脚本全结果列表逐位/逐字节相等。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：逐位/逐字节全结果比对断言
    """
    rn = ms_new.search(q, k, only_file, corpus)
    rr = ms_ref.search(q, k, only_file, corpus)
    tn, tr = rows_tuple(rn), rows_tuple(rr)
    if rn == rr and tn == tr and (not require_nonempty or len(rn) > 0):
        print(f"[PASS] {label:<18} q={q!r:<28} 共 {len(rn)} 条全等")
        return True, rn
    print(f"[FAIL] {label:<18} q={q!r:<28} 不等（new={len(rn)} ref={len(rr)}）\n  new={rn}\n  ref={rr}")
    return False, rn


def main():
    """运行套件算子逐位对照、合成算子/OR 同分 tie 对照与未定义域行为断言。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：全量算子 parity 与未定义域回归锚
    """
    if len(sys.argv) != 3:
        print("用法：python smoke_operator_parity.py <reference_mem_search.py> <corpus_dir>")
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

    ok = True
    with tempfile.TemporaryDirectory() as td:
        # --- 1) corpus_dir 对应套件的全部算子查询 ---
        suite, op_cases = pick_operator_cases(corpus)
        ms_new.DB_OVERRIDE = str(Path(td) / "new_corpus.sqlite")
        ms_ref.DB_OVERRIDE = str(Path(td) / "ref_corpus.sqlite")
        try:
            ms_new.build(corpus, rebuild=True)
            ms_ref.build(corpus, rebuild=True)
            if suite is not None:
                if not op_cases:
                    print(f"FAIL: 套件 {suite} 未匹配到算子查询用例")
                    ok = False
                else:
                    print(f"套件 {suite} 算子对照（共 {len(op_cases)} 条）：")
                    for c in op_cases:
                        ok &= compare_search(
                            f"suite:{suite}", c["q"], 50, None, corpus, ms_ref, require_nonempty=True)[0]
            else:
                print("提示：corpus_dir 未匹配 mem_testcases.json 套件，跳过套件段，继续合成段")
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

        # --- 2) 合成语料算子等价形 + OR 同分 tie 查询 + 未定义域行为 ---
        syn_corpus = Path(td) / "syn_memory"
        syn_corpus.mkdir()
        make_synthetic_corpus(syn_corpus)
        ms_new.DB_OVERRIDE = str(Path(td) / "new_syn.sqlite")
        ms_ref.DB_OVERRIDE = str(Path(td) / "ref_syn.sqlite")
        try:
            ms_new.build(syn_corpus, rebuild=True)
            ms_ref.build(syn_corpus, rebuild=True)

            syn_queries = [
                ("合成引号短语", '"入口规则语义分离"', None),
                ("合成词+短语", '覆盖 "批量覆盖"', None),
                ("合成排除", "模板 -内部标记", None),
                ("合成OR活分支", "炉号 OR zzqqxx", None),
                ("合成OR同分tie1", "tokenx OR tokeny", None),
                ("合成OR同分tie2", "tokeny OR tokenx", None),
                ("合成同组同分tie", "tokenx tokeny", None),
                ("合成--file命中", "tokenx", "tie-a"),
            ]
            for label, q, ofile in syn_queries:
                passed, rn = compare_search(label, q, 10, ofile, syn_corpus, ms_ref, require_nonempty=True)
                ok &= passed
                if label.startswith("合成") and "tie" in label and passed:
                    if len(rn) < 2 or rn[0]["score"] != rn[1]["score"]:
                        print(f"FAIL[{label}]: 未形成真正同分 tie（scores={[r['score'] for r in rn]}）")
                        ok = False
                    else:
                        print(f"  ↳ 确认同分 tie：{rn[0]['file']}({rn[0]['score']}) vs {rn[1]['file']}({rn[1]['score']})")

            # 未定义域行为：k=0 / 空查询 / --file 无命中 / 纯排除组 -> []
            undef_cases = [
                ("未定义域 k=0", "tokenx", 0, None),
                ("未定义域 空查询", "", 5, None),
                ("未定义域 空查询空白", "   ", 5, None),
                ("未定义域 --file无命中", "tokenx", 5, "zzz_nonexistent_file"),
                ("未定义域 纯排除组", "-tokenx", 5, None),
            ]
            for label, q, k, ofile in undef_cases:
                p, _ = compare_search(label, q, k, ofile, syn_corpus, ms_ref, require_nonempty=False)
                ok &= p
                rn = ms_new.search(q, k, ofile, syn_corpus)
                if rn != []:
                    print(f"FAIL[{label}]: 期望 []，实际 {rn}")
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

    print("算子逐位对照冒烟：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
