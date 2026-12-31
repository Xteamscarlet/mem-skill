# -*- coding: utf-8 -*-
"""冒烟：归一化预计算等价性差分守卫（schema6，三小写域列，先 lower 再归一化）。

差分参照＝内联旧式实现（逐字复刻 schema5 `_group_passes` ms:462-482 的「整段 lower → sub」顺序），
新式＝按「每段先 lower 再归一化」构造 body_ns/body_fl/body_low（简报 S3）与 agg_ns/agg_fl/agg_low
（简报 S5），交给五参 `_group_passes(agg_ns, agg_fl, agg_low, phrases, excludes)` 判定。
断言：
 1) 新 _group_passes 为五参签名（旧单参 agg 签名跑必红：TypeError）；
 2) 逐用例断言 agg_ns 与旧 nospace 逐字相等、agg_fl 与旧 flat.strip() 逐字相等、agg_low 与旧 low 逐字相等；
 3) 逐用例 × 短语/排除查询断言匹配判定（True/False）与旧式实现全等；
 4) build 落库的三列逐块等于「先 lower 再归一化」式（含 final-sigma 块：正文小写后为 ς）；
    split_chunks 输出与库内 heading/body/doclen 与冻结参照逐块全等（锚定 lstrip('# ') 剥空格怪癖不改）；
 5) 端到端 search：schema6 新脚本 vs 冻结参照 reference_mem_search.py 全结果逐位全等（含 heading 字段本身）；
    另以专项用例覆盖空标题行块「## 」「##\t」「##」——新脚本与参照的标题同为「空串」，全字段逐位全等。

合成语料、零项目专名。拷到部署目录（与 mem_search.py 同目录）后运行：
 python smoke_norm.py [reference_mem_search.py]
退出码：0 全部等价 / 1 有不等价 / 2 参数或环境问题。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：归一化预计算差分守卫（先 lower 再归一化 vs 旧整段 lower→sub，含 sigma 回归）
  2026-12-31 | qwen4-max | WorkBuddy | 新增 body_low 篡改判别断言（证明邻近加成读存储列而非现场 lower）
  2026-12-31 | qwen4-max | WorkBuddy | 补空标题行块的新旧差分、落库与参照逐块全等锚定
  2026-12-31 | qwen4-max | WorkBuddy | T2 自清：签名回到五参（对齐简报 S5）；删 h_real 哨兵剥离用例（search 中不可达）；
                                       空标题专项改为「含 heading 字段在内全等」的更强断言；split_chunks 改全字段全等；
                                       删掉与已移除的 HEADING_FALLBACK/stored_heading 相关的换算逻辑，注释与 PASS 文案如实
"""
import contextlib
import importlib.util
import inspect
import io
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

RE_WS = re.compile(r"\s+")

# 块字段构造式（与 build 落列同式；故意不调用被测脚本的辅助函数，保持独立判别力）
def ns_of(s: str) -> str:
    """小写域去空白：先 lower 再 \\s+ 删除（简报 S3/S5）。"""
    return RE_WS.sub("", s.lower())


def fl_of(s: str) -> str:
    """小写域单空格扁平：先 lower 再 \\s+→空格 并 strip（简报 S3/S5）。"""
    return RE_WS.sub(" ", s.lower()).strip()


def low_of(s: str) -> str:
    """小写原文本：仅 lower。"""
    return s.lower()


# ---------------------------------------------------------------------------
# 内联旧式差分参照：逐字复刻 schema5 _group_passes(ms:462-482) 的整段 lower → sub 顺序
# ---------------------------------------------------------------------------
def old_group_passes(agg: str, phrases, excludes) -> bool:
    """旧式父组过滤（差分参照，逐字复刻旧 _group_passes 主体）。"""
    low = agg.lower()
    nospace = re.sub(r"\s+", "", low)
    flat = re.sub(r"\s+", " ", low)
    for ph in phrases:
        pl = ph.lower()
        ph_ns = re.sub(r"\s+", "", pl)
        ph_fl = re.sub(r"\s+", " ", pl).strip()
        if not ph_ns:
            continue
        if ph_ns in nospace or (ph_fl and ph_fl in flat):
            continue
        return False
    for ex in excludes:
        el = ex.lower()
        if re.search(r"[\u4e00-\u9fa5]", ex):
            if el in nospace:
                return False
        elif re.search(r"\b" + re.escape(el) + r"\b", low):
            return False
    return True


def old_agg_domains(heading: str, bodies) -> tuple:
    """旧式整段聚合（ms:663 + ms:462-464 旧序）：返回 (low, nospace, flat, flat.strip(), agg 原文)。"""
    agg = heading + "\n" + "\n".join(bodies)
    low = agg.lower()
    return low, re.sub(r"\s+", "", low), re.sub(r"\s+", " ", low), re.sub(r"\s+", " ", low).strip(), agg


def new_chunk_domains(heading: str, bodies):
    """新式（简报 S3/S5）：块先 lower 再归一化落列，父组按小写域拼接；返回五参元组 + 三聚合域。"""
    cols = [(b, ns_of(b), fl_of(b), low_of(b)) for b in bodies]  # (body, body_ns, body_fl, body_low)
    doc_parts = cols  # 本差分用例的 bodies 已按文档行序给出
    h_ns = ns_of(heading)
    h_fl = fl_of(heading)
    agg_ns = h_ns + "".join(p[1] for p in doc_parts)
    agg_fl = " ".join(x for x in [h_fl] + [p[2] for p in doc_parts] if x)
    agg_low = (heading + "\n" + "\n".join(p[0] for p in doc_parts)).lower()
    return (agg_ns, agg_fl, agg_low), (agg_ns, agg_fl, agg_low), cols


# ---------------------------------------------------------------------------
# 用例矩阵（合成语料零专名）：(标签, heading, bodies（文档行序）)
# ---------------------------------------------------------------------------
CASES = [
    ("大写正文短语", "Mixed Case", ["Alpha Beta Gamma", "delta epsilon"]),
    ("块尾sigma+下块字母(sigma回归)", "Η", ["ΟΔΟΣ", "Alpha"]),
    ("块尾sigma+下块希腊字母", "ΟΣ", ["ΛΟΓΟΣ", "ΑΒΓ"]),
    ("标题尾sigma+首块字母", "ΔΟΣ", ["alpha", "beta"]),
    ("块尾sigma+下块大写Σ", "ΤΙΤΛΟΣ", ["ΛΟΓΟΣ", "ΣΙΓΜΑ"]),
    ("全大写ASCII词尾s转Σ", "STATUS", ["ALPHAS", "DELTA"]),
    ("词尾s+下块字母", "TITLES", ["alphas", "beta"]),
    ("空body", "Empty Body", ["", "alpha beta"]),
    ("纯空白body", "Blank Body", ["   ", "\t\t", "　", "alpha\tbeta"]),
    ("空heading", "", ["Alpha Beta", "alpha beta gamma"]),
    ("空heading空body", "", [""]),
    ("混合空白变体", "Mixed\t\r\nBlank　", ["alpha\r\nbeta", "gamma\tdelta　", "​alpha beta"]),
    ("短语跨标题-正文边界", "Alpha", ["beta gamma", "delta"]),
    ("短语跨标题-正文边界(大写)", "ALPHA", ["BETA gamma"]),
    ("排除词跨续块拆字", "拆字样例", ["前半判", "定后半"]),
    ("CJK跨换行排除", "跨行拆字", ["甲判", "定乙"]),
    ("CJK跨换行短语", "换行短语", ["边界短语", "命中测试结束"]),
    ("ASCII词边界", "Boundary", ["xalphay alpha_alphabet alphabet alpha beta", "alpha"]),
    ("大小写不敏感", "MiXeD", ["AlPhA   BeTa", "GAMMA delta"]),
    ("全空白heading", "   \t ", ["alpha beta", "　"]),
    ("只有空白的续块在中间", "Heading", ["alpha", " \n\t　", "beta gamma"]),
]

# 短语/排除查询（(phrases, excludes)），对每个用例逐一做新旧差分
QUERY_SET = [
    (["alpha beta"], []),
    (["Alpha Beta"], []),
    (["ALPHA  BETA"], []),
    (["οδος alpha"], []),
    (["οδοςαλφα"], []),
    (["λοσοδός"], []),
    (["λογος αβγ"], []),
    (["δοσαλφα"], []),
    (["σιγμα"], []),
    (["ςalpha"], []),
    (["salpha"], []),
    (["alphas beta"], []),
    (["alphasbeta"], []),
    (["alpha"], []),
    (["  alpha   beta  "], []),
    (["​alpha"], []),
    (["alpha​beta"], []),
    (["\talpha\r\nbeta"], []),
    (["alpha beta gamma"], []),
    (["alpha beta　gamma"], []),
    (["　"], []),
    (["​"], []),
    (["  "], []),
    (["判定"], []),
    (["边界短语命中测试"], []),
    (["mixed blank alpha"], []),
    ([""], []),
    (["  "], []),
    (["οδος"], []),
    (["οδός"], []),
    (["η οδος"], []),
    (["tiτλος"], []),
    (["τιτλος λογος"], []),
    ([], ["alpha"]),
    ([], ["ALPHA"]),
    ([], ["xalphay"]),
    ([], ["alphay"]),
    ([], ["beta"]),
    ([], ["​alpha"]),
    ([], ["alpha_beta"]),
    ([], ["alphaal"]),
    ([], ["判定"]),
    ([], ["判 定"]),
    ([], ["　判定"]),
    ([], ["定"]),
    (["alpha"], ["delta"]),
    (["alpha beta"], ["delta"]),
    (["alpha beta"], ["Alpha"]),
    (["οδος alpha"], ["alpha"]),
    ([], ["ΟΣ"]),
    ([], ["η"]),
    (["gamma"], ["δelta"]),
    (["alphas"], ["beta"]),
    (["x"], ["y"]),
    (["a"], ["a"]),
    (["βήτα"], []),
    (["žluť"], []),
    (["straße"], []),
]


def check_signature() -> bool:
    """断言 _group_passes 为五参签名（旧 (agg, phrases, excludes) 签名跑必红）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：五参签名守卫
      2026-12-31 | qwen4-max | WorkBuddy | T2 自清：回到五参（对齐简报 S5），移除 h_real 第 6 参
    """
    fn = getattr(ms, "_group_passes", None)
    if fn is None:
        print("FAIL[签名]: 缺少 ms._group_passes")
        return False
    try:
        params = list(inspect.signature(fn).parameters)
    except (TypeError, ValueError) as e:
        print(f"FAIL[签名]: 无法读取 _group_passes 签名（{e}）")
        return False
    expect = ["agg_ns", "agg_fl", "agg_low", "phrases", "excludes"]
    if params != expect:
        print(f"FAIL[签名]: _group_passes 参数 {params} != {expect}")
        return False
    print(f"PASS[签名]: _group_passes({', '.join(params)})")
    return True


def check_differential() -> bool:
    """逐用例：三聚合域逐字相等 + 全部查询的新旧判定全等。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：新旧差分断言
    """
    ok = True
    n_cmp = 0
    n_true = n_false = 0
    for label, heading, bodies in CASES:
        o_low, o_ns, o_flat, o_flat_s, o_agg = old_agg_domains(heading, bodies)
        five, new_dom, cols = new_chunk_domains(heading, bodies)
        n_ns, n_fl, n_low = new_dom
        problems = []
        if n_ns != o_ns:
            problems.append(f"agg_ns != 旧 nospace\n    new={n_ns!r}\n    old={o_ns!r}")
        if n_fl != o_flat_s:
            problems.append(f"agg_fl != 旧 flat.strip()\n    new={n_fl!r}\n    old={o_flat_s!r}")
        if n_low != o_low:
            problems.append(f"agg_low != 旧 low\n    new={n_low!r}\n    old={o_low!r}")
        if problems:
            ok = False
            print(f"FAIL[域 {label}]: " + "；".join(problems))
            continue
        for phrases, excludes in QUERY_SET:
            old_r = old_group_passes(o_agg, phrases, excludes)
            try:
                new_r = bool(ms._group_passes(five[0], five[1], five[2], phrases, excludes))
            except TypeError as e:
                print(f"FAIL[判定 {label}]: 五参调用报 TypeError: {e}")
                return False
            n_cmp += 1
            n_true += old_r
            n_false += (not old_r)
            if new_r != old_r:
                ok = False
                print(f"FAIL[判定 {label}]: phrases={phrases!r} excludes={excludes!r} "
                      f"new={new_r} old={old_r}\n  heading={heading!r} bodies={bodies!r}")
                print(f"  new_dom={new_dom!r}\n  old_dom={(o_ns, o_flat, o_low)!r}")
    if ok:
        print(f"PASS[差分]: {len(CASES)} 用例 × {len(QUERY_SET)} 查询 = {n_cmp} 次判定全等"
              f"（True {n_true} / False {n_false}），agg_ns/agg_fl/agg_low 逐字相等")
    if n_true == 0 or n_false == 0:
        print("FAIL[判别力]: 判定结果须同时含 True 与 False（用例集失效）")
        ok = False
    return ok


def check_storage() -> bool:
    """build 落库的三列逐块等于「先 lower 再归一化」式；含 final-sigma 块的 ς 断言。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：三列落库断言
    """
    ok = True
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        (corpus / "norm-notes.md").write_text(
            "# 归一笔记\n\n"
            "## Η\nΟΔΟΣ\nAlpha\n\n"
            "## ΛΟΓΟΣ\nΟΣ\nAlpha\n\n"
            "## Mixed　\nAlpha\r\nBeta\t　\n\n"
            "## blank\n   \n\t\n\n"
            "##  \nalpha beta\n\n"
            "## \t\n\t　\n\n"
            "##\n　\nx\n",
            encoding="utf-8", newline="")
        # 参照口径：分块与库内 body 与冻结参照逐块全等（锚定 lstrip('# ') 的剥空格怪癖不改）
        ref_mod = load_ref(HERE / "reference_mem_search.py")
        raw_text = (corpus / "norm-notes.md").read_text(encoding="utf-8")
        # 合成语料同时含「##  」「## 」「##\t」三种空标题行。split_chunks 返回 (heading, l0, l1, body)，
        # 四项须与冻结参照逐块逐字全等——空标题行的标题两侧同为「空串」，不得引入占位串
        new_parts, ref_parts = ms.split_chunks(raw_text), ref_mod.split_chunks(raw_text)
        if new_parts != ref_parts:
            print(f"FAIL[落库]: split_chunks 与冻结参照不一致（切块/标题/行号语义被改动）\n"
                  f"  new={new_parts}\n  ref={ref_parts}")
            ok = False
        elif not any(p[0] == "" for p in new_parts):
            print(f"FAIL[落库]: 语料未产出空标题块（用例失效）new={new_parts}")
            ok = False
        db = Path(td) / "norm.sqlite"
        ms.DB_OVERRIDE = str(db)
        try:
            ms.build(corpus, rebuild=True)
            ref_mod.DB_OVERRIDE = str(Path(td) / "norm_ref.sqlite")
            ref_mod.build(corpus, rebuild=True)
            rc = sqlite3.connect(Path(td) / "norm_ref.sqlite")
            try:
                ref_rows = rc.execute("SELECT heading, body, doclen FROM chunk ORDER BY id").fetchall()
            finally:
                rc.close()
            res = ms.search("alpha", 5, None, corpus)
            ref_res = ref_mod.search("alpha", 5, None, corpus)
        finally:
            ms.close_connections()
            getattr(ref_mod, "close_connections", lambda: None)()
            for _c in list(getattr(ref_mod, "_CONN", {}).values()):
                try:
                    _c.close()
                except Exception:
                    pass
            ms.DB_OVERRIDE = None
            ref_mod.DB_OVERRIDE = None
        conn = sqlite3.connect(db)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(chunk)")}
            missing = [c for c in ("body_ns", "body_fl", "body_low") if c not in cols]
            if missing:
                print(f"FAIL[落库]: chunk 表缺列 {missing}（现有 {sorted(cols)}）")
                return False
            ver = conn.execute("SELECT v FROM meta WHERE k='schema_version'").fetchone()
            if not ver or ver[0] != "6":
                print(f"FAIL[落库]: meta.schema_version={ver}，期望 ('6',)")
                ok = False
            rows = conn.execute("SELECT heading, body, body_ns, body_fl, body_low, doclen FROM chunk").fetchall()
        finally:
            conn.close()
        if not res:
            print("FAIL[落库]: 检索 alpha 无命中")
            ok = False
        if not rows:
            print("FAIL[落库]: chunk 表为空（语料构造失效）")
            return False
        bad = 0
        sigma_seen = 0
        strip_bad = 0
        # 落库 heading/body/doclen 与参照逐块全等（空标题行块亦记空串、doclen 不含标题词项）
        if [(r[0], r[1], r[5]) for r in rows] != ref_rows:
            print(f"FAIL[落库]: 库内 heading/body/doclen 与冻结参照不一致\n  new={[(r[0], r[1], r[5]) for r in rows]!r}\n  ref={ref_rows!r}")
            ok = False
        else:
            print(f"PASS[落库对照]: split_chunks 位置与库内 heading/body/doclen 与冻结参照逐块全等（{len(rows)} 块）；"
                  f"库内 heading={[r[0] for r in rows]}")
        for head, body, b_ns, b_fl, b_low, _dl in rows:
            exp = (RE_WS.sub("", body.lower()), RE_WS.sub(" ", body.lower()).strip(), body.lower())
            if (b_ns, b_fl, b_low) != exp:
                bad += 1
                ok = False
                print(f"FAIL[落库]: {head!r} 三列不符\n  got={(b_ns, b_fl, b_low)!r}\n  exp={exp!r}")
            # Σ 回归：语料中该块以 Σ 结尾（落库 body 经分块 strip 后去掉了末行换行，故以「非结尾符号」判：
            # 含 Σ 且结尾为 Σ/换行，或小写域已含 ς）——块尾 Σ（紧邻下一块以字母开头）小写须为 ς、词中 Σ 须为 σ，
            # 证明「先 lower 再归一化」（逐块独立 lower）而非「先拼后 lower」（跨块语境会翻转）
            if "Σ" in body and (body.endswith("Σ") or "ς" in b_low):
                sigma_seen += 1
                # 断言对象＝Σ 所在行（Σ\n 与下一段 Alpha 同块）：行尾 Σ 小写为 ς、词中 Σ 为 σ
                sigma_line = [ln for ln in body.splitlines() if "Σ" in ln][-1]  # 正文行（首行是标题「## …」）
                line_low = sigma_line.lower()
                # 「先拼后 lower」反例判据：Σ 行与下一段 Alpha 之间是换行 → 拼后 lower 会把「Σ\n」变小写 σ；
                # 本实现逐块独立 lower，故块内不存在「σ 紧跟换行」（U+03C3 + LF），且 Σ 行行尾为词尾 ς
                want_low = body.lower()
                want_ns = RE_WS.sub("", want_low)
                MEDIAL = "\u03c3"
                checks = {"low==body.lower": b_low == want_low, "ns==sub": b_ns == want_ns,
                          "line endswith final-sigma": line_low.endswith("\u03bf\u03c2"),
                          "no medial-sigma before newline": (MEDIAL + "\n") not in want_low,
                          "body_low endswith alpha": b_low.endswith("alpha")}
                if not all(checks.values()):
                    ok = False
                    print(f"FAIL[落库sigma]: {head!r} 不符 {checks} line_low={line_low!r} want_low={want_low!r} "
                          f"want_ns={want_ns!r} got_low={b_low!r} got_ns={b_ns!r}")
            if body != body.strip():
                strip_bad += 1
        if bad == 0 and rows:
            print(f"PASS[落库]: {len(rows)} 块三列均等于「先 lower 再归一化」式，schema_version=6")
        if sigma_seen < 2:
            print(f"FAIL[落库sigma]: 语料未产生足量的 Σ 结尾块（{sigma_seen} < 2，用例失效）")
            ok = False
        if strip_bad:
            print(f"FAIL[落库空白]: {strip_bad} 块落库 body 首尾含空白（与分块 strip 口径不符）")
            ok = False
        # 显式字符串直接校验「先 lower 再归一化」构造式（含纯空白 body、U+3000/U+200B/\r\n/tab）——
        # 语料经分块 strip 后不会留下纯空白块，故以直接调用构造式补足该类用例
        synth = ["   ", "\t\r\n　", "Alpha\t　\r\nBeta ​", "ΟΔΟΣ", "Η", ""]
        bad_s = [s for s in synth if (RE_WS.sub("", s.lower()), RE_WS.sub(" ", s.lower()).strip(), s.lower())
                 != (ns_of(s), fl_of(s), low_of(s))]
        if bad_s:
            print(f"FAIL[构造式]: 自建构造式与逐字式不符 {bad_s!r}")
            ok = False
        else:
            print(f"PASS[构造式]: 纯空白/tab/CRLF/U+3000/U+200B/Σ/空串显式样例三列构造式一致（{len(synth)} 例）")
        # 落库语料的 search 结果与冻结参照逐位全等（含 heading 字段本身，不做任何换算）
        if res != ref_res or not ref_res:
            print(f"FAIL[落库对照]: search('alpha') 与参照不等\n  new={res}\n  ref={ref_res}")
            ok = False
        else:
            print(f"PASS[落库对照]: search('alpha') 与参照逐位全等（命中 {len(res)} 条）")
    return ok


def check_body_low_tamper() -> bool:
    """body_low 篡改判别：触发邻近加成的块，其存储列 body_low 被外部改写后，同查询分数必须下降。
    证明邻近加成确实读 chunk.body_low 存储列，而不是对 body 现场 body.lower()——
    若实现被改回 body.lower()，篡改存储列不影响分数 → 本断言必红（判别力）。
    恢复＝--rebuild 同口径重建后分数逐位复原。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：body_low 篡改判别断言（T2 评审 Minor#3）
    """
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        # 目标块：两个查询词紧邻（跨度远小于 PROX_SPAN=300）→ 触发 ×PROX_BONUS 邻近加成；
        # 干扰块：正文不含查询词（不会被命中），保证 N 与 idf 不受影响
        (corpus / "prox-notes.md").write_text(
            "# 邻近样例\n\n## 邻近块\nalpha beta 两个词紧邻出现，跨度很小。\n\n"
            "## 干扰块\n与查询无关的正文。\n", encoding="utf-8")
        q = "alpha beta"
        db = Path(td) / "prox.sqlite"
        ms.DB_OVERRIDE = str(db)
        try:
            quiet_call = contextlib.redirect_stdout(io.StringIO())
            with quiet_call:
                ms.build(corpus, rebuild=True)
            base = ms.search(q, 5, None, corpus)
            if not base:
                print("FAIL[body_low篡改]: 前置——邻近语料无命中（用例构造失效）")
                return False
            file, l0 = base[0]["file"], base[0]["l0"]
            conn = sqlite3.connect(db)
            try:
                row = conn.execute("SELECT id, body_low FROM chunk WHERE file=? AND l0=?", (file, l0)).fetchone()
            finally:
                conn.close()
            if not row or "alpha" not in row[1] or "beta" not in row[1]:
                print(f"FAIL[body_low篡改]: 前置——目标块 body_low 不含查询词（{row!r}）")
                return False
            cid = row[0]
            # 实现把组分数 round 到 4 位小数：失去邻近加成后的期望＝round(原分/PROX_BONUS, 4)
            expect = round(base[0]["score"] / ms.PROX_BONUS, 4)
            ms.close_connections()
            conn = sqlite3.connect(db)
            try:
                conn.execute("UPDATE chunk SET body_low=? WHERE id=?", ("zzz不存在串", cid))
                conn.commit()
            finally:
                conn.close()
            tampered = ms.search(q, 5, None, corpus)
            got = tampered[0]["score"] if tampered else None
            if got is not None and got >= base[0]["score"] - 1e-9:
                print(f"FAIL[body_low篡改]: 篡改 body_low 后分数未下降（原 {base[0]['score']}，现 {got}）——"
                      f"邻近加成未读取存储列（实现是否回退为 body.lower()？）")
                return False
            if got != expect:
                print(f"FAIL[body_low篡改]: 篡改后分数 {got} 与「仅失去邻近加成」的期望 {expect} 不符")
                return False
            # 恢复：按 build(rebuild=True) 同口径重建后，分数逐位复原
            ms.close_connections()
            with contextlib.redirect_stdout(io.StringIO()):
                ms.build(corpus, rebuild=True)
            restored = ms.search(q, 5, None, corpus)
            if restored != base:
                print(f"FAIL[body_low篡改]: 重建后结果未复原\n  base={base}\n  restored={restored}")
                return False
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
    print(f"PASS[body_low篡改]: 目标块 id={cid} 存储 body_low 被改写后分数 {base[0]['score']} -> {got}"
          f"（= round(原值/PROX_BONUS, 4) = {expect}），重建后逐位复原（证明邻近加成读取存储列）")
    return True


def load_ref(path: Path):
    """以独立模块名加载冻结参照脚本（不调用其任何新 API）。"""
    spec = importlib.util.spec_from_file_location("mem_search_ref_norm", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_empty_heading(corpus: Path, ms_new, ms_ref) -> bool:
    """空标题行「##」「## 」「##\t」块：新脚本与冻结参照的 heading 均为空串，
    故全字段（含 heading 本身）逐位全等，本测试不做任何标题换算。
    查询集含「无标题」短语与「-无标题」排除等字面量用例：若实现里引入占位标题串并泄漏进匹配域或返回标题，
    这些用例必红（旧式 agg = "" + "\n" + 正文 的口径被破坏）。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：空标题行块的新旧差分（分数逐位）
      2026-12-31 | qwen4-max | WorkBuddy | T2 自清：改「含 heading 字段在内全等」的更强断言（删掉原恒等的哨兵换算），文案如实
      2026-12-31 | qwen4-max | WorkBuddy | T2 自清：移除对 HEADING_FALLBACK/stored_heading 的依赖（占位往返已删，标题恒为空串）
    """
    ok = True
    n = 0
    n_blank = 0
    # 空标题行块的返回标题只能是空串，或空串 + 续块注记「（含 N 个续块）」
    re_note = re.compile(r"^（含 \d+ 个续块）$")

    queries = ('"alpha beta"', '"alpha 制表符空标题行"', '"alpha 无空格井号"', "Alpha Beta",
               "空标题行 -zzqqxx", "alpha -制表符", "无标题", '"无标题 alpha"', "标题",
               '"alpha" -无标题', "alpha -无标题", '"alpha 制表符空标题行" -无标题')
    for q in queries:
        for k in (5, 50):
            rn = ms_new.search(q, k, None, corpus)
            rr = ms_ref.search(q, k, None, corpus)
            if rn != rr:
                ok = False
                print(f"FAIL[空标题]: q={q!r} k={k} 全字段不等\n  new={rn}\n  ref={rr}")
            for r in rn:
                if r["heading"] == "" or re_note.match(r["heading"]):
                    n_blank += 1
            n += len(rn)
    if ok and n and n_blank:
        print(f"PASS[空标题]: {len(queries)} 查询 × k∈{{5,50}} 空标题行块全字段（含 heading）与参照逐位全等，"
              f"标题为空串（可带续块注记）、无任何占位串（命中 {n} 条，其中空标题块 {n_blank} 条）")
    elif not n:
        print("FAIL[空标题]: 无命中（用例失效）")
        ok = False
    elif not n_blank:
        print("FAIL[空标题]: 未命中任何空标题行块（用例失效）")
        ok = False
    return ok


def check_end_to_end(ref_path: Path) -> bool:
    """端到端：含 sigma/大写/混合空白/跨续块/排除/空标题行的合成语料，新旧全结果（含 heading 字段）逐位全等。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：端到端差分断言（新脚本 vs 冻结参照）
      2026-12-31 | qwen4-max | WorkBuddy | T2 自清：注释如实——语料本就含空标题行（原注释写「不含」有误）
    """
    if not ref_path.is_file():
        print(f"FAIL[端到端]: 参照脚本不存在：{ref_path}")
        return False
    ms_ref = load_ref(ref_path)
    with tempfile.TemporaryDirectory() as td:
        corpus = Path(td) / "memory"
        corpus.mkdir()
        (corpus / "sigma-notes.md").write_text(
            "# ΣΙΓΜΑ\n\n## Η\nΟΔΟΣ\nAlpha\n\n"
            "## Λόγος\nΛΟΓΟΣ\nΑΒΓ\n\n"
            "## STATUS\nALPHAS\nDELTA\n\n"
            "## TITLES\nalphas\nbeta\n", encoding="utf-8")
        (corpus / "mixed-notes.md").write_text(
            "# Mixed Notes\n\n"
            "## Mixed Case\nAlpha Beta Gamma\nDELTA epsilon\n\n"
            "## Mixed\tBlank　\nalpha\r\nbeta\n\ngamma\tdelta　​alpha beta\n\n"
            "##  \nalpha beta 空标题行\n\n"
            "## \t\n　\nalpha 制表符空标题行\n\n"
            "##\n　\nalpha 无空格井号行\n\n"
            "## Alpha\nbeta gamma delta\n\n"
            "## 拆字样例\n前半判\n定后半\n\n"
            "## Boundary\nxalphay alphabet alpha beta\n\n"
            "## 换行短语\n边界短语\n命中测试结束\n\n"
            "## Blank\n \n\t　\n", encoding="utf-8")
        (corpus / "long-notes.md").write_text(
            "# 长节笔记\n\n## 长节跨块\n" + ("填充段落 alpha 内容占位。\n" * 260)
            + "alphas\n" + "beta 收尾段落。\n", encoding="utf-8")
        (corpus / "empty-notes.md").write_text(
            "# \n\n## \nAlpha Beta\n\n##   \n　\n\n## empty\n   \n\n##\n　\nAlpha 无空格井号\n", encoding="utf-8")
        queries = [
            "alpha beta", '"alpha beta"', '"Alpha Beta"', '"ALPHA  BETA"', '"οδος alpha"', '"οδοςαλφα"',
            '"λογος αβγ"', '"alphas beta"', '"alphasbeta"', '"alpha beta gamma"', '"alpha beta　gamma"',
            '"οδος\nAlpha"', '"ΟΔΟΣ Alpha"', '"ΟΔΟΣΑΛΦΑ"', '"οδος\\nalpha"', '"οδοσαλφα"', '"οδος αλφα"',
            '"mixed blank alpha"', "alpha -delta", "alpha -xalphay", "alpha -beta", "alpha -​alpha",
            "判定 -判定", "拆字 -判定", '"边界短语命中测试"', "边界 -判定", "alphas -beta",
            "alpha OR οδος", '"οδος alpha" OR "alphas beta"', "delta -epsilon", "boundary -alphabet",
            "epsilon gamma delta", "alpha gamma delta -beta", "beta -δelta", "ΟΣ", "Η οδος", "titles",
        ]
        db_n = Path(td) / "new.sqlite"
        db_r = Path(td) / "ref.sqlite"
        ms.DB_OVERRIDE = str(db_n)
        ms_ref.DB_OVERRIDE = str(db_r)
        try:
            ms.build(corpus, rebuild=True)
            ms_ref.build(corpus, rebuild=True)
            ok = True
            hits = 0
            for q in queries:
                for k in (5, 50):
                    rn = ms.search(q, k, None, corpus)
                    rr = ms_ref.search(q, k, None, corpus)
                    if rn != rr:
                        ok = False
                        print(f"FAIL[端到端]: q={q!r} k={k} 不等\n  new={rn}\n  ref={rr}")
                    hits += len(rn)
            if ok:
                print(f"PASS[端到端]: {len(queries)} 查询 × k∈{{5,50}} 新脚本与冻结参照全结果（含 heading 字段）逐位全等"
                      f"（累计命中 {hits} 条）")
            # 语料含「## 」「##\t」「##」空标题行，故上面的全等比对已覆盖空标题块；
            # 下面再以占位串字面量查询做专项判别（占位串若泄漏进匹配域或返回标题，必红）
            ok &= check_empty_heading(corpus, ms, ms_ref)
            if hits == 0:
                print("FAIL[端到端]: 累计命中为 0（语料/用例失效）")
                ok = False
        finally:
            ms.close_connections()
            getattr(ms_ref, "close_connections", lambda: None)()
            ms.DB_OVERRIDE = None
            ms_ref.DB_OVERRIDE = None
    return ok


def main():
    if len(sys.argv) > 2:
        print("用法：python smoke_norm.py [reference_mem_search.py]")
        return 2
    ref_path = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else HERE / "reference_mem_search.py"
    print(f"jieba={ms.HAVE_JIEBA}  schema_version={ms.SCHEMA_VERSION}  参照={ref_path.name}")
    ok = True
    ok &= check_signature()
    ok &= check_differential()
    ok &= check_storage()
    ok &= check_body_low_tamper()
    ok &= check_end_to_end(ref_path)
    print("归一化预计算差分冒烟：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
