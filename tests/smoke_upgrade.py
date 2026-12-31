# -*- coding: utf-8 -*-
"""冒烟：索引自愈 —— schema 版本分支 + 标签指纹分支 + 跨脚本 schema5→6 升级。

四个分支（全部在 %TEMP% 独立临时目录中，合成语料零专名）：
 ① schema 版本分支：新脚本建临时库 → 外部 sqlite3 连接把 meta.schema_version 改 "5" 并 commit/close →
    ms.close_connections() → 再 search → 断言打印 ms.REBUILD_NOTICE（常量取值）、meta.schema_version=="6"、
    chunk 表 pragma 含 body_ns/body_fl/body_low、检索命中；
 ② 指纹分支：把 mem_search.py + mem_tags.json + mem_alias.json 拷进 %TEMP% 独立目录（HERE=副本目录），
    importlib 加载该副本建库 → 改副本 mem_tags.json 字节（加一个键）→ close → search →
    断言打印重建日志、meta.tags_hash 变化且等于新指纹、检索命中；
 ④ 缺列自愈分支：新脚本建库 → 外部连接 ALTER TABLE chunk DROP COLUMN body_ns（版本不变）→ close_connections →
    search → 断言出现含 REBUILD_NOTICE 的重建提示、检索命中且与原结果全等、三列恢复、第二次不再重建；
③ 跨脚本升级分支：冻结参照 reference_mem_search.py（schema5，无 close_connections API）以独立
    DB_OVERRIDE 临时路径 build 建 schema5 库（退出参照连接用 getattr 防御）→ 新脚本 DB_OVERRIDE
    指同一路径首次 search → 断言重建日志、meta=6、三列在、命中；再断言第二次 search 不再重建
    （幂等）、未定义域行为保持（k=0/空查询/--file 无命中/纯排除组 → []）。

close 纪律：每个 TemporaryDirectory 的 finally 中先 close_connections 再退出上下文；
参照模块无 close_connections API，一律 getattr 防御。

拷到部署目录（与 mem_search.py 同目录）后运行：
  python smoke_upgrade.py [reference_mem_search.py]
退出码：0 全过 / 1 有失败 / 2 参数或环境问题。
@修改记录
  2026-12-31 | qwen4-max | WorkBuddy | 新建：升级双分支守卫（schema 版本 + tags_hash 指纹）+ 跨脚本 schema5→6 升级序列
  2026-12-31 | qwen4-max | WorkBuddy | T3 评审 Minor#1：REBUILD_NOTICE 文案钉点（含关键子串「自动全量重建」，防常量值被整体改写而断言同源失效）
"""
import contextlib
import importlib.util
import inspect
import io
import json
import shutil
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

NORM_COLS = ("body_ns", "body_fl", "body_low")
NOTICE = getattr(ms, "REBUILD_NOTICE", None)  # 重建提示以脚本常量为准，不在测试里硬编码字面串
if not isinstance(NOTICE, str) or not NOTICE:
    print("FAIL[前置]: mem_search 缺少模块级常量 REBUILD_NOTICE（str 且非空）")
    sys.exit(1)
REBUILD_MARK = NOTICE
if "自动全量重建" not in NOTICE:
    # 文案钉点（T3 评审 Minor#1）：断言与被断言同源，须另钉关键子串，防常量值被整体改写而全绿
    print("FAIL[前置]: REBUILD_NOTICE 文案缺关键子串「自动全量重建」")
    sys.exit(1)
TAGS_JSON = {"alpha-notes.md": "甲标签 alpha beta 笔记"}
ALIAS_JSON = {"甲": ["alpha"]}


def quiet(fn, *args, **kwargs):
    """调用 fn 并捕获 stdout，返回 (返回值, 打印文本)。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ret = fn(*args, **kwargs)
    return ret, buf.getvalue()


def make_corpus(d: Path) -> Path:
    """合成语料（零专名）：大小写混合 + sigma 块。"""
    corpus = d / "memory"
    corpus.mkdir(parents=True, exist_ok=True)
    (corpus / "alpha-notes.md").write_text(
        "# 甲笔记\n\n## Alpha 小节\nAlpha Beta 说明文字。\n\n## Η\nΟΔΟΣ\nAlpha\n\n"
        "## 拆字样例\n前半判\n定后半\n", encoding="utf-8")
    (corpus / "beta-notes.md").write_text(
        "# 乙笔记\n\n## Beta 小节\nbeta gamma 说明文字。\n", encoding="utf-8")
    return corpus


def read_db(db: Path):
    """外部只读打开库，返回 (schema_version, tags_hash, chunk 列名集合)。"""
    conn = sqlite3.connect(db)
    try:
        meta = dict(conn.execute("SELECT k, v FROM meta"))
        cols = {r[1] for r in conn.execute("PRAGMA table_info(chunk)")}
    finally:
        conn.close()
    return meta.get("schema_version"), meta.get("tags_hash"), cols


def assert_upgraded(tag: str, db: Path, res, out: str, ok=True) -> bool:
    """统一断言：重建日志 + meta==6 + 三列在 + 命中。"""
    good = True
    ver, _h, cols = read_db(db)
    if REBUILD_MARK not in out:
        print(f"FAIL[{tag}]: 未打印重建日志（stdout={out.strip()!r}）")
        good = False
    if ver != "6":
        print(f"FAIL[{tag}]: meta.schema_version={ver!r}，期望 '6'")
        good = False
    missing = [c for c in NORM_COLS if c not in cols]
    if missing:
        print(f"FAIL[{tag}]: chunk 表缺列 {missing}（现有 {sorted(cols)}）")
        good = False
    if not res:
        print(f"FAIL[{tag}]: 重建后检索 alpha 无命中")
        good = False
    if good:
        print(f"PASS[{tag}]: 重建日志有，schema_version=6，三列在（{','.join(NORM_COLS)}），"
              f"命中 {len(res)} 条 top1={res[0]['file']}:{res[0]['l0']}")
    return good


def branch_schema_version() -> bool:
    """分支①：外部把 meta.schema_version 改 "5" → search 触发重建。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：schema 版本分支
    """
    with tempfile.TemporaryDirectory() as td:
        corpus = make_corpus(Path(td))
        db = Path(td) / "upgrade_schema.sqlite"
        ms.DB_OVERRIDE = str(db)
        try:
            quiet(ms.build, corpus, rebuild=True)
            _r, out0 = quiet(ms.search, "alpha", 5, None, corpus)
            if REBUILD_MARK in out0:
                print(f"FAIL[分支①前置]: 刚建好的库 search 即触发重建（stdout={out0.strip()!r}）")
                return False
            if ms.SCHEMA_VERSION != "6":
                print(f"FAIL[分支①前置]: SCHEMA_VERSION={ms.SCHEMA_VERSION!r}，期望 '6'")
                return False
            ms.close_connections()
            conn = sqlite3.connect(db)
            try:
                conn.execute("INSERT OR REPLACE INTO meta VALUES('schema_version','5')")
                conn.commit()
            finally:
                conn.close()
            ver, _h, _c = read_db(db)
            if ver != "5":
                print(f"FAIL[分支①前置]: 外部改版本未生效（{ver!r}）")
                return False
            res, out = quiet(ms.search, "alpha", 5, None, corpus)
            ok = assert_upgraded("分支① schema版本", db, res, out)
            res2, out2 = quiet(ms.search, "alpha", 5, None, corpus)
            if REBUILD_MARK in out2 or not res2 or res2 != res:
                print(f"FAIL[分支①幂等]: 升级后第二次 search 行为异常（stdout={out2.strip()!r}）")
                ok = False
            else:
                print("PASS[分支①幂等]: 升级后第二次 search 不再重建，结果全等")
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
    return ok


def load_copy(dst: Path, mod_name: str):
    """importlib 加载 %TEMP% 独立目录中的 mem_search.py 副本。"""
    spec = importlib.util.spec_from_file_location(mod_name, str(dst / "mem_search.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def branch_fingerprint() -> bool:
    """分支②：临时 HERE 副本改 mem_tags.json 字节 → search 触发重建。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：标签指纹分支
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        copy_dir = root / "tool_copy"
        copy_dir.mkdir()
        for name in ("mem_search.py", "mem_tags.json", "mem_alias.json"):
            if not (HERE / name).is_file():
                print(f"FAIL[分支②前置]: 缺少 {HERE / name}（部署目录需含 mem_tags.json/mem_alias.json）")
                return False
            shutil.copyfile(HERE / name, copy_dir / name)
        corpus = make_corpus(root)
        db = root / "upgrade_fp.sqlite"
        mod = load_copy(copy_dir, "mem_search_copy_fp")
        mod.DB_OVERRIDE = str(db)
        try:
            if mod.HERE.resolve() != copy_dir.resolve():
                print(f"FAIL[分支②前置]: 副本 HERE={mod.HERE} 未指向副本目录 {copy_dir}")
                return False
            quiet(mod.build, corpus, rebuild=True)
            _r, out0 = quiet(mod.search, "alpha", 5, None, corpus)
            if REBUILD_MARK in out0:
                print(f"FAIL[分支②前置]: 刚建好的库 search 即触发重建（stdout={out0.strip()!r}）")
                return False
            _v0, h0, _c = read_db(db)
            orig = json.loads((copy_dir / "mem_tags.json").read_text(encoding="utf-8"))
            changed = dict(orig)
            changed["upgrade-probe-notes.md"] = "升级探针 新增键 upgrade probe"
            (copy_dir / "mem_tags.json").write_text(
                json.dumps(changed, ensure_ascii=False, indent=2), encoding="utf-8")
            mod.close_connections()
            res, out = quiet(mod.search, "alpha", 5, None, corpus)
            ok = assert_upgraded("分支② 标签指纹", db, res, out)
            _v1, h1, _c = read_db(db)
            if not h0 or not h1 or h1 == h0:
                print(f"FAIL[分支② 指纹]: meta.tags_hash 未变化（{h0!r} -> {h1!r}）")
                ok = False
            elif h1 != mod.source_fingerprint():
                print(f"FAIL[分支② 指纹]: meta.tags_hash={h1!r} != 新指纹 {mod.source_fingerprint()!r}")
                ok = False
            else:
                print(f"PASS[分支② 指纹]: meta.tags_hash {h0} -> {h1}（等于新指纹）")
            res2, out2 = quiet(mod.search, "alpha", 5, None, corpus)
            if REBUILD_MARK in out2 or res2 != res:
                print(f"FAIL[分支②幂等]: 重建后第二次 search 行为异常（stdout={out2.strip()!r}）")
                ok = False
            else:
                print("PASS[分支②幂等]: 重建后第二次 search 不再重建，结果全等")
        finally:
            getattr(mod, "close_connections", lambda: None)()
    return ok


def branch_cross_script(ref_path: Path) -> bool:
    """分支③：冻结参照建 schema5 库 → 新脚本首次 search 自动升 6。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：跨脚本升级分支（参照模块 getattr 防御）
    """
    if not ref_path.is_file():
        print(f"FAIL[分支③前置]: 参照脚本不存在：{ref_path}")
        return False
    spec = importlib.util.spec_from_file_location("mem_search_ref_upgrade", str(ref_path))
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    has_api = hasattr(ref, "close_connections")
    with tempfile.TemporaryDirectory() as td:
        corpus = make_corpus(Path(td))
        db = Path(td) / "cross_upgrade.sqlite"
        ref.DB_OVERRIDE = str(db)
        ms.DB_OVERRIDE = str(db)
        try:
            if ref.SCHEMA_VERSION != "5":
                print(f"FAIL[分支③前置]: 参照 SCHEMA_VERSION={ref.SCHEMA_VERSION!r}，期望 '5'（冻结参照被改动？）")
                return False
            quiet(ref.build, corpus, rebuild=True)
            # 参照模块无 close_connections API：getattr 防御（有则调、无则 no-op），并把参照连接全部关掉
            getattr(ref, "close_connections", lambda: None)()
            if hasattr(ref, "_CONN"):
                for c in list(ref._CONN.values()):
                    try:
                        c.close()
                    except Exception:
                        pass
                ref._CONN.clear()
            ver0, _h0, cols0 = read_db(db)
            if ver0 != "5" or any(c in cols0 for c in NORM_COLS):
                print(f"FAIL[分支③前置]: 参照建库异常 version={ver0!r} cols={sorted(cols0)}")
                return False
            print(f"PASS[分支③前置]: 参照库 schema_version=5 且无三列（参照含 close_connections={has_api}）")
            res, out = quiet(ms.search, "alpha", 5, None, corpus)
            ok = assert_upgraded("分支③ 跨脚本升级", db, res, out)
            res2, out2 = quiet(ms.search, "alpha", 5, None, corpus)
            if REBUILD_MARK in out2 or not res2 or res2 != res:
                print(f"FAIL[分支③幂等]: 升级后第二次 search 行为异常（stdout={out2.strip()!r}）")
                ok = False
            else:
                print("PASS[分支③幂等]: 升级后第二次 search 不再重建，结果全等")
            # 未定义域行为保持（Global Constraints）
            edge = [("k=0", ms.search("alpha", 0, None, corpus)),
                    ("空查询", ms.search("", 5, None, corpus)),
                    ("纯空白查询", ms.search("   ", 5, None, corpus)),
                    ("--file 无命中", ms.search("alpha", 5, "zz-no-such-file", corpus)),
                    ("纯排除组", ms.search("-alpha", 5, None, corpus))]
            bad = [(n, r) for n, r in edge if r != []]
            if bad:
                print(f"FAIL[未定义域]: {bad}")
                ok = False
            else:
                print("PASS[未定义域]: k=0 / 空查询 / 纯空白查询 / --file 无命中 / 纯排除组 均返回 []")
            # sigma 回归：重建后的新脚本 vs 冻结参照，短语跨块结果全等
            rs = ms.search('"οδος alpha"', 50, None, corpus)
            rr = ref.search('"οδος alpha"', 50, None, corpus)
            if rs != rr or not rs:
                print(f"FAIL[sigma]: 短语 'οδος alpha' 新={rs} 参照={rr}")
                ok = False
            else:
                print(f"PASS[sigma]: 短语 'οδος alpha'（块尾 Σ＋下块字母）新旧全等，命中 {len(rs)} 条")
        finally:
            ms.close_connections()
            getattr(ref, "close_connections", lambda: None)()
            ms.DB_OVERRIDE = None
            ref.DB_OVERRIDE = None
    return ok


def branch_missing_columns() -> bool:
    """分支④：meta.schema_version 仍等于 SCHEMA_VERSION，但外部把 chunk 表删掉一列 → search 自愈重建。
    旧实现：版本相等即跳过 init_schema，后续 SELECT 报 OperationalError（红）；
    现实现：connect() 缓存未命中时 PRAGMA table_info(chunk) 发现缺列 → 打印含 REBUILD_NOTICE 的提示，
    同连接 DROP chunk/posting/manifest 后 init_schema（meta 保留）→ 空库检查触发全量重建。
    @修改记录
      2026-12-31 | qwen4-max | WorkBuddy | 新建：缺列自愈分支④（T2 评审 Minor#2 红→绿）
    """
    with tempfile.TemporaryDirectory() as td:
        corpus = make_corpus(Path(td))
        db = Path(td) / "missing_col.sqlite"
        ms.DB_OVERRIDE = str(db)
        ok = True
        try:
            quiet(ms.build, corpus, rebuild=True)
            res0, out0 = quiet(ms.search, "alpha", 5, None, corpus)
            if REBUILD_MARK in out0 or not res0:
                print(f"FAIL[分支④前置]: 刚建好的库 search 异常（stdout={out0.strip()!r}，命中 {len(res0)}）")
                return False
            ms.close_connections()
            conn = sqlite3.connect(db)
            try:
                conn.execute("ALTER TABLE chunk DROP COLUMN body_ns")  # SQLite ≥3.35 支持
                conn.commit()
            finally:
                conn.close()
            ver, _h, cols0 = read_db(db)
            if ver != ms.SCHEMA_VERSION or "body_ns" in cols0:
                print(f"FAIL[分支④前置]: 外部删列未生效（version={ver!r} cols={sorted(cols0)}）")
                return False
            try:
                res, out = quiet(ms.search, "alpha", 5, None, corpus)
            except sqlite3.OperationalError as e:
                print(f"FAIL[分支④ 缺列自愈]: 缺列库 search 抛 OperationalError（未自愈）：{e}")
                return False
            if REBUILD_MARK not in out:
                print(f"FAIL[分支④ 缺列自愈]: 未打印含 REBUILD_NOTICE 的提示（stdout={out.strip()!r}）")
                ok = False
            ver1, _h1, cols1 = read_db(db)
            missing = [c for c in NORM_COLS if c not in cols1]
            if missing or ver1 != ms.SCHEMA_VERSION:
                print(f"FAIL[分支④ 缺列自愈]: 重建后 version={ver1!r}，仍缺列 {missing}（现有 {sorted(cols1)}）")
                ok = False
            if not res or res != res0:
                print(f"FAIL[分支④ 缺列自愈]: 检索结果未复原（命中 {len(res)}，原 {len(res0)}）")
                ok = False
            if ok:
                print(f"PASS[分支④ 缺列自愈]: 提示有，三列恢复（{','.join(NORM_COLS)}），"
                      f"schema_version={ver1}，命中 {len(res)} 条且与原结果全等")
            res2, out2 = quiet(ms.search, "alpha", 5, None, corpus)
            if REBUILD_MARK in out2 or res2 != res0:
                print(f"FAIL[分支④幂等]: 自愈后第二次 search 行为异常（stdout={out2.strip()!r}）")
                ok = False
            else:
                print("PASS[分支④幂等]: 自愈后第二次 search 不再重建，结果全等")
        finally:
            ms.close_connections()
            ms.DB_OVERRIDE = None
    return ok


def main():
    if len(sys.argv) > 2:
        print("用法：python smoke_upgrade.py [reference_mem_search.py]")
        return 2
    ref_path = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else HERE / "reference_mem_search.py"
    print(f"jieba={ms.HAVE_JIEBA}  schema_version={ms.SCHEMA_VERSION}  参照={ref_path.name}")
    ok = True
    ok &= branch_schema_version()
    ok &= branch_fingerprint()
    ok &= branch_cross_script(ref_path)
    ok &= branch_missing_columns()
    print("升级自愈冒烟：" + ("全部通过" if ok else "有失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
