"""核对 GUI 与 CLI 是否功能对齐：对同一批参数跑 core_* 和子进程 CLI，比较结果。

用法（在仓库根目录）：python test/test_alignment.py
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import c3dat as core                                                    # noqa: E402

DAT = ROOT / "test" / "assets.dat"
NEW_HTML = ROOT / "test" / "_new_index.html"
TMP = ROOT / "test" / "_align"
PY = sys.executable


def ensure_new_html() -> None:
    """从测试包里取出 index.html，改一点内容，作为 replace 的输入（幂等）。"""
    if NEW_HTML.exists() and NEW_HTML.stat().st_size > 0:
        return
    b = core.parse_bundle(DAT)
    entry = next(e for e in b.entries if e.name == "index.html")
    with DAT.open("rb") as f:
        f.seek(b.base + entry.offset)
        raw = f.read(entry.size)
    NEW_HTML.write_text(raw.decode("utf-8", errors="ignore").replace(
        "</body>", "<!-- patched by test --></body>"), encoding="utf-8")
    assert NEW_HTML.stat().st_size > entry.size, "替换文件应当比原文件大"


def cli(*args, expect=0):
    p = subprocess.run([PY, str(ROOT / "c3dat.py"), *map(str, args)],
                       capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == expect, f"CLI {' '.join(map(str,args))} -> {p.returncode}\n{p.stdout}\n{p.stderr}"
    return p


def main():
    if not DAT.exists():
        print(f"跳过：找不到测试样本 {DAT}（256 MB 大文件不入库，请自行放入 test/ 目录）")
        return 0
    ensure_new_html()
    if TMP.exists():
        shutil.rmtree(TMP)
    TMP.mkdir(parents=True)

    # 1) info：GUI 的文本和 CLI 的文本逐行一致
    p = cli("info", DAT)
    res = core.core_info(DAT)
    assert p.stdout.splitlines() == res.data["text"], "info 文本不一致"
    pj = cli("info", DAT, "--json")
    assert json.loads(pj.stdout) == res.data["info"], "info JSON 不一致"

    # 2) unpack：两边都拆到不同目录，出来的文件清单一致
    gui_dir, cli_dir = TMP / "gui_unpack", TMP / "cli_unpack"
    res = core.core_unpack(DAT, gui_dir)
    cli("unpack", DAT, "-o", cli_dir)
    files_gui = sorted(p.relative_to(gui_dir).as_posix() for p in gui_dir.rglob("*") if p.is_file())
    files_cli = sorted(p.relative_to(cli_dir).as_posix() for p in cli_dir.rglob("*") if p.is_file())
    assert files_gui == files_cli, "unpack 文件清单不一致"
    assert len(files_gui) == 439, len(files_gui)

    # 3) pack：GUI 与 CLI 打出来的字节完全一致
    g_pack, c_pack = TMP / "gui.dat", TMP / "cli.dat"
    res = core.core_pack(gui_dir, g_pack, check=DAT)
    cli("pack", cli_dir, "-o", c_pack, "--check", DAT)
    assert g_pack.read_bytes() == c_pack.read_bytes(), "pack 结果字节不一致"
    assert res.ok and res.data["verify"].changed == [], "pack 后不应有变化"

    # 4) replace：GUI 与 CLI 结果一致，且 verify 报告同一处变化
    g_rep, c_rep = TMP / "gui_rep.dat", TMP / "cli_rep.dat"
    spec = f"index.html={NEW_HTML}"
    res = core.core_replace(DAT, g_rep, [spec], check=DAT)
    cli("replace", DAT, "-o", c_rep, "--set", spec, "--check", DAT)
    assert g_rep.read_bytes() == c_rep.read_bytes(), "replace 结果字节不一致"
    assert [c[0] for c in res.data["verify"].changed] == ["index.html"]

    # 5) verify：文本一致
    p = cli("verify", DAT, g_rep, "--hash")
    res = core.core_verify(DAT, g_rep, do_hash=True)
    assert p.stdout.splitlines() == res.data["verify_text"], "verify 文本不一致"

    # 6) dump-hex：文本一致
    p = cli("dump-hex", DAT, "-n", 128)
    res = core.core_dump_hex(DAT, 128)
    assert p.stdout.splitlines() == res.data["lines"], "dump-hex 文本不一致"

    # 7) updata：OK（基准样本缺失时跳过，由 make-fixture 生成）
    BASELINE = ROOT / "tests" / "fixtures" / "baseline"
    if (BASELINE / "assets.dat").exists():
        p = cli("updata")
        assert p.returncode == 0 and "结论     : OK" in p.stdout
    else:
        print("跳过：基准样本不存在（python c3dat.py make-fixture <dat> 可生成）")

    # 8) 错误路径：非空目录不加 --force、输出已存在不加 --force
    assert not core.core_unpack(DAT, gui_dir).ok, "非空目录应拒绝"
    cli("unpack", DAT, "-o", cli_dir, expect=2)
    assert not core.core_pack(gui_dir, g_pack).ok, "已存在的输出应拒绝"
    cli("pack", cli_dir, "-o", c_pack, expect=2)
    assert not core.core_replace(DAT, g_rep, [spec]).ok
    cli("replace", DAT, "-o", c_rep, "--set", spec, expect=2)

    # 9) 参数校验一致
    try:
        core.core_info(DAT, "37,33,4")
        raise AssertionError("layout 写法错误时应当报错")
    except core.BundleError as e:
        assert "8 或 9 个数字" in str(e)
    try:
        core.read_replacements(["index.html"])
        raise AssertionError("--set 缺等号时应当报错")
    except core.BundleError:
        pass

    shutil.rmtree(TMP)
    print("GUI/CLI 对齐测试全部通过（info / unpack / pack / replace / verify / dump-hex / updata / 错误路径）")


if __name__ == "__main__":
    main()
