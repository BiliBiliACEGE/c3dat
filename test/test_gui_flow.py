"""在离屏 Qt 下驱动 GUI 的按钮，验证每个功能页真的走通（不只是 core 函数）。"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication           # noqa: E402

import c3dat as core                                # noqa: E402
import c3dat_gui as gui                             # noqa: E402


def pump(app, w, sec):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.02)
        if not w._busy:
            break
    app.processEvents()


def main():
    # 离屏测试里屏蔽模态框，避免任何弹出对话框把测试挂死
    import PySide6.QtWidgets as QW

    QW.QMessageBox.information = staticmethod(lambda *a, **k: QW.QMessageBox.Ok)
    QW.QMessageBox.warning = staticmethod(lambda *a, **k: QW.QMessageBox.Ok)
    QW.QMessageBox.critical = staticmethod(lambda *a, **k: QW.QMessageBox.Ok)

    app = QApplication([])
    w = gui.MainWindow()
    w.resize(1240, 800)
    w.show()
    app.processEvents()

    dat = ROOT / "test" / "assets.dat"
    if not dat.exists():
        print(f"跳过：找不到测试样本 {dat}（256 MB 大文件不入库，请自行放入 test/ 目录）")
        return 0
    w.load_file(str(dat))
    pump(app, w, 3)
    assert w.bundle is not None and w.table.rowCount() == 438

    # —— 拆包页
    out = ROOT / "test" / "_gui_full"
    if out.exists():
        import shutil
        shutil.rmtree(out)
    w.unpack_from.set_path(str(dat))
    w.unpack_out.set_path(str(out))
    w.do_unpack()
    pump(app, w, 30)
    assert not w._busy, "拆包任务没结束"
    assert (out / "manifest.json").exists()
    assert len([p for p in out.rglob("*") if p.is_file()]) == 439
    assert "完成" in w.unpack_log.toPlainText()

    # —— 打包页（带 --check）
    packed = ROOT / "test" / "_gui_packed.dat"
    if packed.exists():
        packed.unlink()
    w.pack_dir.set_path(str(out))
    w.pack_out.set_path(str(packed))
    w.pack_check.set_path(str(dat))
    w.do_pack()
    pump(app, w, 60)
    assert not w._busy, "打包任务没结束"
    assert packed.stat().st_size == dat.stat().st_size
    assert "变化条目 0" in w.pack_log.toPlainText(), w.pack_log.toPlainText()[-500:]

    # —— 替换页（带 --check + --hash）
    repl = ROOT / "test" / "_gui_replaced.dat"
    if repl.exists():
        repl.unlink()
    new_html = ROOT / "test" / "_new_index.html"
    w._add_rep_row("index.html", str(new_html))
    w.replace_dat.set_path(str(dat))
    w.replace_out.set_path(str(repl))
    w.replace_check.set_path(str(dat))
    w.replace_hash.setChecked(True)
    w.do_replace()
    pump(app, w, 60)
    assert not w._busy, "替换任务没结束"
    log = w.replace_log.toPlainText()
    assert "完成" in log and "index.html" in log and "变化条目 1" in log, log[-800:]

    # —— 校验页
    w.verify_a.set_path(str(dat))
    w.verify_b.set_path(str(repl))
    w.verify_hash.setChecked(True)
    w.do_verify()
    pump(app, w, 60)
    assert not w._busy, "校验任务没结束"
    log = w.verify_log.toPlainText()
    assert "变化条目 1" in log and "含内容变化" in log, log[-800:]

    # —— 信息页：导出所选条目 + 哈希
    w.tabs.setCurrentIndex(0)
    w.table.selectAll()
    w.hash_selected()
    pump(app, w, 10)
    assert any(r.sha256 for r in w.table._rows), "哈希没算出来"
    # 导出所选
    d = ROOT / "test" / "_gui_extract"
    if d.exists():
        import shutil
        shutil.rmtree(d)
    d.mkdir()
    import PySide6.QtWidgets as QW
    QW.QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: str(d))
    w.extract_selected()
    assert len([p for p in d.rglob("*") if p.is_file()]) == 438

    # —— updata 对话框走一遍（定时器打开、再定时器关掉，避免 exec() 阻塞测试）
    from PySide6.QtCore import QTimer

    QTimer.singleShot(300, w.check_updata)
    QTimer.singleShot(600, lambda: [
        x.reject() for x in app.topLevelWidgets()
        if x is not w and x.windowTitle().startswith("检查格式兼容性")
    ])
    pump(app, w, 8)
    for x in app.topLevelWidgets():
        assert not (x is not w and x.windowTitle().startswith("检查格式兼容性")), "对话框没关掉"

    import shutil
    for p in (out, d):
        shutil.rmtree(p, ignore_errors=True)
    for p in (packed, repl):
        p.unlink(missing_ok=True)
    print("GUI 各功能页离屏驱动测试全部通过（拆包/打包/替换/校验/导出/哈希/updata 对话框）")


if __name__ == "__main__":
    main()
