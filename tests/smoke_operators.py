# -*- coding: utf-8 -*-
"""冒烟：查询算子（短语 "..." / 排除 -词 / OR）—— 合成语料、零项目专名、可移植。

拷到部署目录（与 mem_search.py 同目录）后运行：
  python smoke_operators.py
退出码：0 全过；1 有失败。
基线（T2 版）无 parse_query / 多组 search / parse_known_args：
  结构断言 AttributeError、短语/排除/OR 性质失败、CLI 裸 -词 exit 2 → 本测试必红。
覆盖性质：
  短语跨换行（双通道归一）、短语跨续块（父组聚合）、排除清空、排除非存在词不影响、
  词中连字符非排除、容错（空引号/孤立 -/首尾连续 OR）、引号内 OR 字面量（结构）、
  无算子恒等透传、OR 活分支 top1∈相关集、CLI parse_known_args 不 exit 2。
  另含 snippet 分数序锚定续块（fix-round1 反目标判别：合并组 snippet 须分数降序，非文档行序）、
  跨换行CJK排除（「判\n定」拆字块须被去空白子串通道排除，旧原文子串实现必红）。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：算子红测（合成语料覆盖全部边界性质 + CLI 回收）
  2026-12-31 | qwen4-max | WorkBuddy | fix-round1：连字符串改纯合成 alpha-beta-gamma、恒等串改 盘点 add（零专名）；
                                    补 snippet 分数序锚定续块判别断言
  2026-12-31 | qwen4-max | WorkBuddy | T4 minors：补跨换行CJK排除断言 + split-notes 拆字合成块（TDD 先红）
  2026-12-31 | qwen4-max | WorkBuddy | finally 中在 TemporaryDirectory 清理前调用 ms.close_connections() 释放文件锁
  2026-12-31 | qwen4-max | WorkBuddy | T1 评审 Minor#3：模块级 @修改记录 各行缩进恢复为 2 空格（仅排版，零行为变化）
"""
import subprocess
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
    """合成语料（零项目专名）：
    boundary-notes —— 节内「边界短语\\n命中测试」跨换行；
    judge-notes    —— 仅含「判定」相关块（排除清空/非存在词对照）；
    hyphen-notes   —— 含连字符串 alpha-beta-gamma（词中连字符非排除）；
    or-alpha/or-beta —— 各含唯一 ASCII 词（OR 活分支相关集）；
    split-notes    —— 仅含「判\\n定」跨行拆字块（跨换行CJK排除判别）。
    long-section 由 make_cross_chunk_corpus 单独构造（跨续块短语）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：算子合成语料
      2026-12-31 | qwen4-max | WorkBuddy | 补 split-notes 拆字块（标题不含连续「判定」，判别去空白排除通道）
    """
    (d / "boundary-notes.md").write_text(
        "# 边界笔记\n\n## 短语跨行\n这里测试边界短语\n命中测试的跨行匹配。\n",
        encoding="utf-8")
    (d / "judge-notes.md").write_text(
        "# 判定笔记\n\n## 判定规则\n判定流程说明，判定结果需复核。\n\n"
        "## 判定复核\n判定异议走复核通道，判定口径保持一致。\n",
        encoding="utf-8")
    (d / "hyphen-notes.md").write_text(
        "# 连字符笔记\n\n## 连字符样例\n参考 alpha-beta-gamma 这个标识串。\n",
        encoding="utf-8")
    (d / "or-alpha.md").write_text(
        "# 甲专题\n\n## oralpha 专题\noralpha 唯一标识内容。\n", encoding="utf-8")
    (d / "or-beta.md").write_text(
        "# 乙专题\n\n## orbeta 专题\norbeta 唯一标识内容。\n", encoding="utf-8")
    # 拆字块：正文仅「判\n定」跨行，标题刻意不含连续「判定」——
    # 旧实现排除走原文子串抓不到拆字块（必红），去空白通道才能排除
    (d / "split-notes.md").write_text(
        "# 拆字笔记\n\n## 拆字样例\n判\n定\n", encoding="utf-8")


def make_cross_chunk_corpus(d: Path):
    """构造长节切续块、短语跨父+续块边界的语料。
    用 split_chunks 探测填充行数，使短语前半/后半落在不同续块且无单块同时含两者，
    保证「短语必须靠父组聚合才命中」（单块过滤必失败）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：跨续块短语合成语料（探测填充行数定位块边界）
    """
    half1, half2 = "跨块短语前半段", "后半段跨块短语"
    chosen = None
    for n in range(0, 60):
        for pad in range(0, 80):
            lines = ["# 长节笔记", "", "## 长节跨块", ""]
            for i in range(n):
                lines.append(f"填充行{i:03d}：" + "仓" * 60)
            if pad > 0:
                lines.append("调" * pad)  # 垫行细调，使块边界恰落在前半/后半之间
            lines += [half1, half2, "收尾说明行。"]
            text = "\n".join(lines) + "\n"
            parent = [(h, b) for h, _, _, b in ms.split_chunks(text)
                      if ms.RE_CONT.sub("", h) == "长节跨块"]
            i1 = next((i for i, (h, b) in enumerate(parent) if half1 in b), None)
            i2 = next((i for i, (h, b) in enumerate(parent) if half2 in b), None)
            if (len(parent) >= 2 and i1 is not None and i2 is not None and i1 != i2
                    and not any(half1 in b and half2 in b for h, b in parent)):
                chosen = text
                break
        if chosen is not None:
            break
    if chosen is None:
        raise RuntimeError("无法构造跨续块短语语料（填充行数探测失败）")
    (d / "long-section.md").write_text(chosen, encoding="utf-8")
    return half1 + half2


def check(name, fn):
    """跑单项性质断言，异常转 FAIL（红测期 parse_query 缺失会 AttributeError）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：单项断言包装（异常转 FAIL 便于红测汇总）
    """
    try:
        ok = fn()
    except Exception as e:
        print(f"FAIL[{name}]: 异常 {type(e).__name__}: {e}")
        return False
    print(("PASS" if ok else "FAIL") + f"[{name}]")
    return bool(ok)


def main():
    results = []
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        make_corpus(corpus)
        cross_phrase = make_cross_chunk_corpus(corpus)
        ms.DB_OVERRIDE = str(Path(td) / "ops.sqlite")
        try:
            ms.build(corpus, rebuild=True)

            # --- parse_query 结构断言 ---
            def t_quote_or():
                g = ms.parse_query('"A OR B"')
                return len(g) == 1 and "A OR B" in g[0]["phrases"]
            results.append(check("引号内OR字面量", t_quote_or))

            def t_identity():
                g = ms.parse_query('盘点 add')
                return len(g) == 1 and g[0]["text"] == '盘点 add' \
                    and g[0]["phrases"] == [] and g[0]["excludes"] == []
            results.append(check("无算子恒等透传", t_identity))

            def t_or_split():
                g = ms.parse_query('A OR B')
                return len(g) == 2 and g[0]["text"] == 'A' and g[1]["text"] == 'B'
            results.append(check("OR切组", t_or_split))

            def t_exclude_parse():
                g = ms.parse_query('判定 -判定')
                return len(g) == 1 and g[0]["text"] == '判定' and g[0]["excludes"] == ['判定']
            results.append(check("排除解析", t_exclude_parse))

            def t_toleration():
                for q in ('"', '""', '-', 'A OR', 'OR A', 'A OR OR B'):
                    ms.parse_query(q)  # 不崩溃
                return True
            results.append(check("容错解析", t_toleration))

            # --- search 性质断言 ---
            def t_phrase_newline():
                return bool(ms.search('"边界短语命中测试"', 5, None, corpus))
            results.append(check("短语跨换行", t_phrase_newline))

            def t_phrase_cross_chunk():
                res = ms.search('"' + cross_phrase + '"', 5, None, corpus)
                return bool(res) and res[0]["file"] == "long-section.md"
            results.append(check("短语跨续块", t_phrase_cross_chunk))

            def t_exclude_clear():
                return ms.search('判定 -判定', 5, None, corpus) == []
            results.append(check("排除清空", t_exclude_clear))

            def t_exclude_cjk_newline():
                # 跨换行CJK排除：split-notes 拆字块「判\n定」在去空白后含「判定」，
                # 必须被排除通道剔除；旧实现 el in low 原文子串抓不到 → 本断言红
                res = ms.search('判定 -判定', 10, None, corpus)
                return all(r["file"] != "split-notes.md" for r in res)
            results.append(check("跨换行CJK排除", t_exclude_cjk_newline))

            def t_exclude_absent():
                return bool(ms.search('判定 -zzqqxx', 5, None, corpus))
            results.append(check("排除非存在词不影响", t_exclude_absent))

            def t_hyphen():
                return bool(ms.search('alpha-beta-gamma', 5, None, corpus))
            results.append(check("词中连字符", t_hyphen))

            def t_search_toleration():
                for q in ('"', '""', '-', 'A OR', 'OR A', 'A OR OR B'):
                    ms.search(q, 5, None, corpus)  # 不崩溃
                return True
            results.append(check("容错检索", t_search_toleration))

            def t_or_live():
                res = ms.search('oralpha OR orbeta', 5, None, corpus)
                files = {r["file"] for r in res}
                return (bool(res) and res[0]["file"] in ("or-alpha.md", "or-beta.md")
                        and {"or-alpha.md", "or-beta.md"} <= files)
            results.append(check("OR活分支top1∈相关集", t_or_live))

            def t_snippet_score_order():
                # 纯关键词「跨块短语」合并组：续块（小块高密度）分数高于父块，
                # snippet 须按分数降序 bodies 锚定续块内容「后半段跨块短语」开头；
                # 若 snippet 误用文档行序则会以父块标题「## 长节跨块」开头 → 判别 fix-round1 反目标回归。
                res = ms.search('跨块短语', 5, None, corpus)
                g = next((r for r in res if r["file"] == "long-section.md"
                          and "续块" in r["heading"]), None)
                return g is not None and g["snippet"].startswith("后半段跨块短语")
            results.append(check("snippet分数序锚定续块", t_snippet_score_order))
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None

        # --- CLI parse_known_args：裸 -词 不被 argparse 拦截 exit 2 ---
        def t_cli():
            db = str(Path(td) / "cli.sqlite")
            cmd = [sys.executable, str(HERE / "mem_search.py"),
                   "判定", "-zzqqxx", "--db", db, "--mem", str(corpus)]
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
            if p.returncode == 2:
                print(f"  CLI exit 2（argparse 拦截 -词）：{p.stderr.strip()[:200]}")
                return False
            return p.returncode == 0
        results.append(check("CLI不exit2", t_cli))

    ok = all(results)
    print(f"算子冒烟：通过 {sum(results)} / {len(results)}　" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
