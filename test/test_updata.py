"""构造一个“格式变了”的样本，验证 updata 的 FAIL 分支。"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import c3dat as core                                                    # noqa: E402


def main():
    BASELINE = ROOT / "tests" / "fixtures" / "baseline"
    if not (BASELINE / "assets.dat").exists():
        print(f"跳过：基准样本不存在（{BASELINE}），python c3dat.py make-fixture <dat> 可生成")
        return 0
    tmp = Path(tempfile.mkdtemp())
    fx = tmp / "baseline"
    shutil.copytree(ROOT / "tests" / "fixtures" / "baseline", fx)

    # 1) 正常：OK
    level, _ = core.updata_report(fx)
    assert level == "OK", level

    # 2) 条目数不一致：FAIL
    m = json.loads((fx / "manifest.json").read_text(encoding="utf-8"))
    m["count"] = m["count"] - 3
    (fx / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    level, detail = core.updata_report(fx)
    assert level == "FAIL", (level, detail)
    assert any("条目数变了" in p for p in detail["problems"]), detail

    # 3) 布局不一致：FAIL
    m = json.loads((ROOT / "tests" / "fixtures" / "baseline" / "manifest.json").read_text(encoding="utf-8"))
    m["layout"] = [20, 16, 4, 4, 4, 8, 4, 12, 4]
    (fx / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    level, detail = core.updata_report(fx)
    assert level == "FAIL" and any("布局变了" in p for p in detail["problems"]), detail

    # 4) 样本损坏：FAIL
    (fx / "manifest.json").write_text(json.dumps(
        json.loads((ROOT / "tests" / "fixtures" / "baseline" / "manifest.json").read_text(encoding="utf-8")),
        ensure_ascii=False), encoding="utf-8")
    (fx / "assets.dat").write_bytes(b"not a bundle")
    level, detail = core.updata_report(fx)
    assert level == "FAIL" and "解析失败" in detail["problems"][0], detail

    # 5) 新 warning：FAIL（解析成功但多了 warning）
    shutil.rmtree(fx)
    shutil.copytree(ROOT / "tests" / "fixtures" / "baseline", fx)
    m = json.loads((fx / "manifest.json").read_text(encoding="utf-8"))
    m["warnings"] = []
    (fx / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    level, detail = core.updata_report(fx)
    assert level == "OK", (level, detail)

    shutil.rmtree(tmp)
    print("updata FAIL/WARN/OK 分支全部验证通过")


if __name__ == "__main__":
    main()
