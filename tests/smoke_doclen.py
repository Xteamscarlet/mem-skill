# -*- coding: utf-8 -*-
"""冒烟：doclen 落表（schema5）—— chunk.doclen 与倒排 SUM(tf) 逐块全等；
avgdl 仅统计 doclen>0 的块（保旧「有倒排的块」统计域，零词块语料分数不变）。

用法（拷到部署目录后运行，HERE 需有 mem_search.py）：
  python smoke_doclen.py <corpus_dir>
退出码：0 全过 / 1 有失败 / 2 参数问题。
基线 schema4 的 chunk 表无 doclen 列 → 本测试必失败（红测）。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：doclen 落表红测（逐 cid 全等 + 零词块 avgdl 新旧口径全等）
  2026-12-31 | qwen4-max | WorkBuddy | 两处 DB_OVERRIDE 的 finally 均先调 ms.close_connections() 释放文件锁
  2026-12-31 | qwen4-max | WorkBuddy | T1 评审 Minor#3：模块级 @修改记录 各行缩进统一为 2 空格（仅排版，零行为变化）
"""
import sys
import sqlite3
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import mem_search as ms  # noqa: E402


def check_doclen_equals_sum_tf(db: Path, label: str) -> bool:
    """逐 cid 断言 chunk.doclen == SUM(tf)（无倒排的零词块 doclen 应为 0）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：doclen 与倒排聚合逐块全等断言
    """
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT c.id, c.doclen, COALESCE(p.s, 0) FROM chunk c "
            "LEFT JOIN (SELECT cid, SUM(tf) AS s FROM posting GROUP BY cid) p ON p.cid = c.id"
        ).fetchall()
    except sqlite3.OperationalError as e:
        print(f"FAIL[{label}]: chunk 表读不到 doclen（{e}）")
        return False
    finally:
        conn.close()
    bad = [(cid, dl, s) for cid, dl, s in rows if dl != s]
    if bad:
        print(f"FAIL[{label}]: {len(bad)} 块 doclen != SUM(tf)，例 {bad[:3]}")
        return False
    print(f"PASS[{label}]: {len(rows)} 块 doclen == SUM(tf) 全等")
    return True


def check_avgdl_domain(db: Path, label: str) -> bool:
    """avgdl 新口径（chunk.doclen>0）与旧口径（posting SUM(tf) GROUP BY）全等。
    旧口径只含有倒排的块；零词块（doclen=0）必须同样被排除，否则分数漂移。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：avgdl 统计域新旧全等断言（保旧域护栏）
    """
    conn = sqlite3.connect(db)
    try:
        old = conn.execute("SELECT cid, SUM(tf) FROM posting GROUP BY cid").fetchall()
        new = conn.execute("SELECT doclen FROM chunk").fetchall()
    except sqlite3.OperationalError as e:
        print(f"FAIL[{label}]: 读不到 doclen（{e}）")
        return False
    finally:
        conn.close()
    old_avg = (sum(s for _, s in old) / len(old)) if old else 1.0
    pos = [dl for (dl,) in new if dl > 0]
    new_avg = (sum(pos) / len(pos)) if pos else 1.0
    if old_avg != new_avg:
        print(f"FAIL[{label}]: avgdl 旧口径 {old_avg!r} != 新口径 {new_avg!r}（零词块混入统计域）")
        return False
    print(f"PASS[{label}]: avgdl 新旧口径全等 = {new_avg!r}（doclen>0 共 {len(pos)} 块）")
    return True


def make_zero_word_corpus(d: Path):
    """合成含零词块的语料：纯数字标题/正文不产生任何词项（doclen=0），
    另有一节 ASCII 词保证索引非空。零词块在旧口径里不进 avgdl 统计域。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：纯数字零词块合成语料
    """
    (d / "numbers.md").write_text(
        "# 99999\n\n## 12345\n67890 24680 13579\n\n"
        "## alpha beta\nalpha beta gamma delta alpha beta\n",
        encoding="utf-8")


def main():
    if len(sys.argv) != 2:
        print("用法：python smoke_doclen.py <corpus_dir>")
        return 2
    corpus = Path(sys.argv[1]).resolve()
    if not corpus.is_dir():
        print(f"语料目录不存在：{corpus}")
        return 2
    ok = True
    with tempfile.TemporaryDirectory() as td:
        # 1) 真实语料：新鲜建库，逐 cid 全等 + avgdl 保旧域
        db1 = Path(td) / "doclen_real.sqlite"
        ms.DB_OVERRIDE = str(db1)
        try:
            ms.build(corpus, rebuild=True)
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
        ok &= check_doclen_equals_sum_tf(db1, "真实语料")
        ok &= check_avgdl_domain(db1, "真实语料")
        # 2) 合成零词块语料：零词块存在、doclen=0、avgdl 新旧全等、检索可用
        zdir = Path(td) / "zero_memory"
        zdir.mkdir()
        make_zero_word_corpus(zdir)
        db2 = Path(td) / "doclen_zero.sqlite"
        ms.DB_OVERRIDE = str(db2)
        try:
            ms.build(zdir, rebuild=True)
            conn = sqlite3.connect(db2)
            try:
                zero = conn.execute(
                    "SELECT COUNT(*) FROM chunk WHERE doclen=0").fetchone()[0]
            except sqlite3.OperationalError as e:
                print(f"FAIL[零词语料]: 读不到 doclen（{e}）")
                ok = False
                zero = -1
            finally:
                conn.close()
            if zero == 0:
                print("FAIL[零词语料]: 没有 doclen=0 的零词块（语料构造失效，测试本身不可信）")
                ok = False
            elif zero > 0:
                print(f"PASS[零词语料]: 零词块 {zero} 个（doclen=0）")
            ok &= check_doclen_equals_sum_tf(db2, "零词语料")
            ok &= check_avgdl_domain(db2, "零词语料")
            res = ms.search("alpha", 5, None, zdir)
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
        if not res:
            print("FAIL[零词语料]: 检索 alpha 无命中（零词块不应破坏检索）")
            ok = False
        else:
            print(f"PASS[零词语料]: 检索 alpha 命中 {len(res)} 条")
    print("doclen 落表冒烟：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
