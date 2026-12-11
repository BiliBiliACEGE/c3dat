"""通过 GitHub API 创建 Release 并上传 exe 产物。

用法：先设置环境变量 GITHUB_TOKEN（repo 权限），再运行：
    python tools/release.py
"""
import json
import os
import sys
import urllib.request
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
if not TOKEN:
    print("请先设置环境变量 GITHUB_TOKEN（GitHub repo 权限的 token）")
    sys.exit(1)
REPO = os.environ.get("GITHUB_REPO", "BiliBiliACEGE/c3dat")
TAG = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("GITHUB_TAG", "v1.0.0")


def api(method, path, data=None, raw=None, ctype="application/json"):
    url = f"https://api.github.com/repos/{REPO}/{path}"
    body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    req.add_header("Accept", "application/vnd.github+json")
    if body is not None:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode()) if r.status != 204 else {}
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read().decode()[:500]}")
        sys.exit(1)


def main():
    exe = ROOT / "dist" / "c3dat.exe"
    if not exe.exists():
        print("找不到 dist/c3dat.exe，先打包")
        sys.exit(1)

    # 1) 创建 Release（tag 不存在时 API 会自动创建）
    print("创建 Release ...")
    status, rel = api("POST", "releases", data={
        "tag_name": TAG,
        "name": f"c3dat {TAG}",
        "body": (
            f"## c3dat {TAG}\n\n"
            "通用 Construct 3 资源包（assets.dat）拆包 / 打包 / 替换 / 校验工具。\n"
            "**同一份代码，既能命令行用，也能直接双击打开图形界面。**\n\n"
            "### 功能\n"
            "- `info` / `unpack` / `pack` / `replace` / `verify` / `dump-hex` 命令行子命令\n"
            "- PySide6 图形界面，五个功能页与 CLI 一一对应，共用同一套核心函数\n"
            "- `updata` 格式兼容性自检（OK / WARN / FAIL），支持 `--remote` 远端版本探测\n"
            "- `make-fixture` 用新版本导出的包刷新基准样本\n\n"
            "### 安装\n"
            "`pip install PySide6`（仅 GUI 需要；纯命令行零依赖）\n\n"
            "### 用法\n"
            "```bash\n"
            "python c3dat.py info assets.dat\n"
            "python c3dat.py unpack assets.dat -o extracted\n"
            "python c3dat.py pack extracted -o assets.new.dat\n"
            "python c3dat.py replace assets.dat -o out.dat --set index.html=new.html\n"
            "python c3dat.py verify a.dat b.dat --hash\n"
            "python c3dat.py updata --remote\n"
            "```\n\n"
            "不带子命令运行即打开图形界面。\n\n"
            "### 测试\n"
            "`python test/test_alignment.py` / `test/test_updata.py` / `test/test_gui_flow.py`\n"
        ),
    })
    print("Release 状态:", status, "id:", rel.get("id"), "tag:", rel.get("tag_name"))

    # 2) 上传 exe 产物
    asset = f"c3dat-{TAG}-windows.exe"
    print(f"上传 {exe.name} -> {asset} ({exe.stat().st_size} 字节) ...")
    status, up = api("POST", f"releases/{rel['id']}/assets?name={asset}",
                     raw=exe.read_bytes(), ctype="application/octet-stream")
    print("上传状态:", status, "name:", up.get("name"), "size:", up.get("size"))
    print("Release URL:", rel.get("html_url"))


if __name__ == "__main__":
    main()
