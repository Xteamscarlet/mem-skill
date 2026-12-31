# -*- coding: utf-8 -*-
"""冒烟：SQL 次数守卫 + _in_chunks 分批单测 + 批量/逐条等价 + LOG_RE 守卫。

拷到部署目录（与 mem_search.py 同目录）后运行：
  python smoke_sqlcount.py
退出码：0 全过；1 有失败。
合成语料、零项目专名、固定规模（qt 与命中远小于 900）。
计数口径：预热一次 search 让缓存连接建立，从 ms._CONN 取缓存连接只包 Connection.execute
（不数 executescript / commit，不用 trace callback）；纯关键词单组 ≤12、OR 双组 ≤16。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：sqlcount/_in_chunks/批量逐条等价/LOG_RE 三重+分批守卫（T1 TDD 红测）
  2026-12-31 | qwen4-max | WorkBuddy | T1 评审 Minor#2/#3/#4：内联参考重连前 close、@修改记录 缩进、工作区行尾 CRLF；
                                       内联参考实现兼容 schema6 五参 _group_passes
"""
import math
import re
import sqlite3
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

import mem_search as ms  # noqa: E402


def make_corpus(d: Path):
    """固定规模合成语料（4 个普通短 md + 1 个逐日日志 2026-12-31.md），零项目专名。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：固定规模通用合成语料（零专名）+ LOG_RE 日志文件
    """
    (d / "a-warehouse.md").write_text(
        "# 仓储说明\n\n"
        "## 仓储盘点流程\n仓储盘点流程包括入库登记、出库核对与定期盘点复核，仓储盘点记录归档备查。\n\n"
        "## 盘点差异处理\n仓储盘点差异需复核单据并更新台账，流程归档留痕。\n",
        encoding="utf-8")
    (d / "b-inspect.md").write_text(
        "# 质检说明\n\n"
        "## 质检归档流程\n质检归档流程要求逐项复核样本，仓储盘点与质检归档统一走标准流程。\n\n"
        "## 质检复核步骤\n质检归档前完成复核确认，确保仓储盘点数据准确。\n",
        encoding="utf-8")
    (d / "c-audit.md").write_text(
        "# 复核指南\n\n"
        "## 归档复核清单\n仓储盘点、质检归档与复核流程按清单逐项检查并归档记录。\n\n"
        "## 流程规范\n标准流程覆盖仓储盘点、质检归档与日常复核步骤。\n",
        encoding="utf-8")
    (d / "d-summary.md").write_text(
        "# 汇总手册\n\n"
        "## 仓储与质检汇总\n仓储盘点流程与质检归档流程汇总说明，复核要点一并归档。\n\n"
        "## 常见问题\n仓储盘点与质检归档常见问题及复核处置流程。\n",
        encoding="utf-8")
    # 逐日日志：匹配 LOG_RE，永不入索引（用于 LOG_RE 守卫）
    (d / "2026-12-31.md").write_text(
        "# 日志\n\n## 日志独占节\nzzlogonlyword 仅出现在逐日日志中。\n",
        encoding="utf-8")


def ref_search_row_by_row(q: str, k=5, only_file=None, mem_dir=None):
    """内联逐词/逐块查询参考实现：用于断言批量 SQL 路径结果与逐条查询全等。
    使用独立连接并在 finally 关闭，避免匿名连接在 Windows 下持有临时目录文件锁。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：逐词/逐块 fetch 内联参考实现（等价性单测）
      2026-12-31 | qwen4-max | WorkBuddy | T1 评审 Minor#2：mtime 增量重建分支重连前先 conn.close()，防旧句柄泄漏
    """
    mem_dir = mem_dir or ms.find_mem_dir()
    conn = sqlite3.connect(ms.db_path(mem_dir))
    try:
        if hasattr(ms, "init_schema"):
            ms.init_schema(conn)
        conn = ms.maybe_rebuild(conn, mem_dir)
        disk = {}
        for p in mem_dir.glob("*.md"):
            if ms.LOG_RE.match(p.name):
                continue
            try:
                disk[p.name] = p.stat().st_mtime
            except FileNotFoundError:
                continue
        seen = {r[0]: r[1] for r in conn.execute("SELECT file, mtime FROM manifest")}
        if set(disk) != set(seen) or any(abs(disk[f] - seen[f]) >= 1 for f in disk):
            # 重连前先关旧句柄，防旧连接引用被覆盖后未关闭（Windows 下持临时目录文件锁）
            try:
                conn.close()
            except Exception:
                pass
            ms.build(mem_dir, rebuild=False)
            conn = sqlite3.connect(ms.db_path(mem_dir))
            if hasattr(ms, "init_schema"):
                ms.init_schema(conn)
        return _ref_search_body(conn, q, k, only_file, mem_dir)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _ref_search_body(conn, q: str, k, only_file, mem_dir):
    """逐词/逐块打分与合并主体（由 ref_search_row_by_row 调用）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：内联参考实现主体
      2026-12-31 | qwen4-max | WorkBuddy | 父组过滤兼容 schema6 五参 _group_passes（三域按旧整段 lower→sub 顺序构造）
    """
    groups = ms.parse_query(q)
    if not groups:
        return []
    n_docs = conn.execute("SELECT COUNT(*) FROM chunk").fetchone()[0] or 1
    alias = ms.load_alias()
    doclen = {cid: dl for cid, dl in conn.execute("SELECT id, doclen FROM chunk")}
    pos = [dl for dl in doclen.values() if dl > 0]
    avgdl = (sum(pos) / len(pos)) if pos else 1.0
    cand = None
    if only_file:
        cand = {r[0] for r in conn.execute(
            "SELECT id FROM chunk WHERE file LIKE ?", (f"%{only_file}%",))}
    cross = {}
    all_qraw = []
    for g in groups:
        score_text = g["text"] + (" " + " ".join(g["phrases"]) if g["phrases"] else "")
        qt = ms.query_terms(score_text, alias)
        if not qt:
            continue
        qraw = [t[2:] for t in qt if t[:2] in ("w:", "a:", "b:")]
        all_qraw.extend(qraw)
        scores = {}
        for t, qw in qt.items():
            rows = conn.execute("SELECT cid, tf FROM posting WHERE term=?", (t,)).fetchall()
            if not rows:
                continue
            idf = math.log(1.0 + (n_docs - len(rows) + 0.5) / (len(rows) + 0.5))
            for cid, tf in rows:
                if cand is not None and cid not in cand:
                    continue
                norm = tf + ms.K1 * (1.0 - ms.B + ms.B * doclen.get(cid, avgdl) / avgdl)
                scores[cid] = scores.get(cid, 0.0) + qw * idf * tf * (ms.K1 + 1) / norm
        if not scores:
            continue
        scored = []
        for cid, d in scores.items():
            row = conn.execute(
                "SELECT file, heading, l0, l1, body, tags FROM chunk WHERE id=?", (cid,)
            ).fetchone()
            if not row:
                continue
            f, head, l0, l1, body, tags = row
            mult = 1.0
            if any(x and x in head.lower() for x in qraw):
                mult *= 1.6
            if tags and any(x and x in tags.lower() for x in qraw):
                mult *= 1.25
            if any(x and x in f.lower() for x in qraw):
                mult *= 1.15
            if len(qraw) >= 2:
                low = body.lower()
                ps = [low.find(x.lower()) for x in qraw if x]
                if all(p >= 0 for p in ps) and max(ps) - min(ps) <= ms.PROX_SPAN:
                    mult *= ms.PROX_BONUS
            scored.append((d * mult, f, head, l0, l1, body))
        scored.sort(reverse=True, key=lambda x: x[0])
        ggroups = {}
        for sc, f, head, l0, l1, body in scored:
            key = (f, ms.RE_CONT.sub("", head))
            if key not in ggroups:
                ggroups[key] = {"score": sc, "file": f, "heading": ms.RE_CONT.sub("", head),
                                "l0": l0, "l1": l1, "parts": [(l0, body)], "merged": 0}
            else:
                gg = ggroups[key]
                gg["merged"] += 1
                gg["l1"] = max(gg["l1"], l1)
                gg["parts"].append((l0, body))
                gg["score"] = max(gg["score"], sc)
        for key, gg in ggroups.items():
            gg["bodies"] = [b for _, b in gg["parts"]]
            doc_bodies = [b for _, b in sorted(gg["parts"], key=lambda x: x[0])]
            factor = max(ms.MERGE_MIN_FACTOR, 1.0 / (1.0 + ms.MERGE_DECAY_K * gg["merged"]))
            gg["score"] = round(gg["score"] * factor, 4)
            agg = gg["heading"] + "\n" + "\n".join(doc_bodies)
            # schema6：_group_passes 为五参（小写域聚合）。内联参考实现保持「旧整段 lower → sub」顺序
            # 构造三域，既兼容新签名，又作为「小写域拼接 ≡ 旧整段归一化」的独立差分参照
            low = agg.lower()
            agg_ns = re.sub(r"\s+", "", low)
            agg_fl = re.sub(r"\s+", " ", low).strip()
            if not ms._group_passes(agg_ns, agg_fl, low, g["phrases"], g["excludes"]):
                continue
            if key not in cross or gg["score"] > cross[key]["score"]:
                cross[key] = gg
    if not cross:
        return []
    ranked = sorted(cross.values(), key=lambda g: g["score"], reverse=True)
    out = []
    for g in ranked[:k]:
        note = f"（含 {g['merged']} 个续块）" if g["merged"] else ""
        out.append({"score": g["score"], "file": g["file"],
                    "heading": g["heading"] + note, "l0": g["l0"], "l1": g["l1"],
                    "snippet": ms.snippet("\n".join(g["bodies"]), all_qraw)})
    return out


def count_execute_calls(fn, target_conn=None):
    """统计 fn() 内 Connection.execute 调用次数（不数 executescript/commit）。
    若指定 target_conn，仅统计针对该缓存连接实例的 Connection.execute；
    若 target_conn 为 None（旧实现无 _CONN 时回退），统计所有 sqlite3.Connection.execute。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：只包 Connection.execute 计数（Python3.12 不可变类型下用 profile 精准挂钩）
    """
    cnt = [0]
    orig_prof = sys.getprofile()

    def prof(_frame, event, func):
        if event == "c_call" and getattr(func, "__name__", None) == "execute":
            owner = getattr(func, "__self__", None)
            if target_conn is not None:
                if owner is target_conn:
                    cnt[0] += 1
            else:
                if isinstance(owner, sqlite3.Connection):
                    cnt[0] += 1

    sys.setprofile(prof)
    try:
        res = fn()
    finally:
        sys.setprofile(orig_prof)
    return res, cnt[0]


def main():
    """执行 SQL 次数守卫、分批单测、批量/逐条等价单测与 LOG_RE 守卫。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：sqlcount/_in_chunks/等价性/LOG_RE 综合守卫
    """
    ok = True
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        make_corpus(corpus)
        db = Path(td) / "sqlcount.sqlite"
        ms.DB_OVERRIDE = str(db)
        try:
            ms.build(corpus, rebuild=True)

            # 1) LOG_RE 守卫：逐日日志永不入索引
            conn = sqlite3.connect(db)
            try:
                mfiles = {r[0] for r in conn.execute("SELECT file FROM manifest")}
            finally:
                conn.close()
            log_hits = ms.search("zzlogonlyword", 5, None, corpus)
            if "2026-12-31.md" not in mfiles and log_hits == []:
                print("PASS[LOG_RE]: manifest 无 2026-12-31.md，search 独占词无命中")
            else:
                print(f"FAIL[LOG_RE]: manifest 含日志={'2026-12-31.md' in mfiles}, search={log_hits}")
                ok = False

            # 2) 预热一次 search（让缓存连接建立），然后从 ms._CONN 取缓存连接只计 Connection.execute
            warm = ms.search("仓储 盘点 流程", 5, None, corpus)
            if not warm:
                print("FAIL[语料健全]: 预热查询无命中")
                ok = False

            has_conn_cache = hasattr(ms, "_CONN") and isinstance(ms._CONN, dict)
            db_key = str(ms.db_path(corpus).resolve())
            cached_conn = ms._CONN.get(db_key) if has_conn_cache else None
            if cached_conn is not None:
                print(f"PASS[连接缓存]: ms._CONN 命中缓存连接 {db_key}")
                target_conn = cached_conn
            else:
                print(f"FAIL[连接缓存]: 缺少 ms._CONN 缓存连接（hasattr={has_conn_cache}）")
                ok = False
                target_conn = None

            q_single = "仓储 盘点 流程 质检 归档"
            q_or = "仓储 盘点 流程 OR 质检 归档 复核"
            q_file = "仓储 盘点 流程"

            r_single, cnt_single = count_execute_calls(
                lambda: ms.search(q_single, 5, None, corpus), target_conn=target_conn)
            r_or, cnt_or = count_execute_calls(
                lambda: ms.search(q_or, 5, None, corpus), target_conn=target_conn)
            r_file, cnt_file = count_execute_calls(
                lambda: ms.search(q_file, 5, "a-warehouse", corpus), target_conn=target_conn)

            if r_single and cnt_single <= 12:
                print(f"PASS[sqlcount 单组]: {cnt_single} 次 execute <= 12（命中 {len(r_single)} 条）")
            else:
                print(f"FAIL[sqlcount 单组]: {cnt_single} 次 execute（预算 <=12，命中 {len(r_single)} 条）")
                ok = False

            if r_or and cnt_or <= 16:
                print(f"PASS[sqlcount OR双组]: {cnt_or} 次 execute <= 16（命中 {len(r_or)} 条）")
            else:
                print(f"FAIL[sqlcount OR双组]: {cnt_or} 次 execute（预算 <=16，命中 {len(r_or)} 条）")
                ok = False

            if r_file and cnt_file <= 12:
                print(f"PASS[sqlcount --file]: {cnt_file} 次 execute <= 12（命中 {len(r_file)} 条）")
            else:
                print(f"FAIL[sqlcount --file]: {cnt_file} 次 execute（预算 <=12，命中 {len(r_file)} 条）")
                ok = False

            # 3) S7 _in_chunks 分批单测
            if not hasattr(ms, "_in_chunks"):
                print("FAIL[_in_chunks]: 缺少 ms._in_chunks 函数")
                ok = False
            else:
                seq = list(range(2500))
                chunks = list(ms._in_chunks(seq, 900))
                flat = [x for c in chunks for x in c]
                if flat == seq and all(len(c) <= 900 for c in chunks) and len(chunks) == 3 \
                        and list(ms._in_chunks([], 900)) == []:
                    print(f"PASS[_in_chunks]: 2500 项分 {len(chunks)} 片（各 {[len(c) for c in chunks]}）展平全等，空列表=[]")
                else:
                    print(f"FAIL[_in_chunks]: 分片异常 lens={[len(c) for c in chunks]} 展平等={flat == seq}")
                    ok = False

            # 4) S7 批量路径结果 vs 逐条查询参考实现全等（抽 2 条查询）
            eq_queries = [
                ("纯关键词单组", "仓储 盘点 流程"),
                ("OR+排除双组", "仓储 盘点 OR 质检 -复核"),
            ]
            for label, eq in eq_queries:
                got = ms.search(eq, 5, None, corpus)
                exp = ref_search_row_by_row(eq, 5, None, corpus)
                if got == exp and len(got) > 0:
                    print(f"PASS[批量==逐条 {label}]: {eq!r} 共 {len(got)} 条全等")
                else:
                    print(f"FAIL[批量==逐条 {label}]: {eq!r} 不等\n  got={got}\n  exp={exp}")
                    ok = False

            # 5) close_connections 清空缓存键 + 再次 search 不报已关闭连接错误
            if hasattr(ms, "close_connections") and hasattr(ms, "_CONN"):
                ms.close_connections()
                if len(ms._CONN) == 0:
                    r_after = ms.search("仓储 盘点", 5, None, corpus)
                    if r_after and db_key in ms._CONN:
                        print(f"PASS[close_connections]: _CONN 清空并可重新检索（命中 {len(r_after)} 条）")
                    else:
                        print(f"FAIL[close_connections]: close 后重新检索失败 r={r_after}")
                        ok = False
                else:
                    print(f"FAIL[close_connections]: close 后 _CONN 未清空（剩余 {len(ms._CONN)} 键）")
                    ok = False
            else:
                print("FAIL[close_connections]: 缺少 close_connections/_CONN")
                ok = False
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None

    print("SQL计数与分批冒烟：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
