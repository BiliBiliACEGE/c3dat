#!/usr/bin/env python3
"""c3dat_gui.py — c3dat 的 PySide6 图形界面。

设计原则：GUI 里 **不做任何格式逻辑**，每个按钮都只是把东西凑成参数、调用
``c3dat.core_*``，再把返回的 ``CommandResult`` 渲染出来。所以 GUI 能做的
事情和 CLI 子命令一一对应：

    info       → 「信息」页（表格 + 结构摘要 + 十六进制头）
    unpack     → 「拆包」页
    pack       → 「打包」页
    replace    → 「替换」页
    verify     → 「校验」页
    updata     → 标题栏的“检查格式兼容性”按钮

直接运行 ``python c3dat_gui.py`` 或 ``python c3dat.py``（不带子命令）都能打开。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSettings, QTimer, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QAction, QCursor, QDesktopServices, QFont, QGuiApplication, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSpinBox, QSplitter, QStyle, QTableWidget, QTableWidgetItem, QTabWidget, QToolButton,
    QToolTip, QVBoxLayout, QWidget,
)

import c3dat as core
from c3dat import BundleError, CommandResult

APP_VERSION = core.APP_VERSION


def icon_path() -> Path | None:
    """定位应用图标：源码运行时找 icon/c3dat.png，打包后找解包目录里的图标。"""
    candidates = []
    if getattr(core, "is_frozen", lambda: False)():
        candidates.append(Path(sys.executable).resolve().parent / "icon" / "c3dat.png")
        mei = getattr(sys, "_MEIPASS", None)
        if mei:
            candidates.append(Path(mei) / "icon" / "c3dat.png")
    candidates.append(Path(core.app_dir()) / "icon" / "c3dat.png")
    for p in candidates:
        if p.exists():
            return p
    return None


def app_icon() -> QIcon:
    p = icon_path()
    if p is not None:
        return QIcon(str(p))
    return QIcon()


# --------------------------------------------------------------- helpers -----
def fmt_size(n: int | None) -> str:
    """带单位的字节数显示（和 CLI 共用 core.fmt_bytes，保证两边一致）。"""
    return core.fmt_bytes(n)


def elide(text: str, n: int = 70) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= n else text[: n - 1] + "…"


class Task(QThread):
    """把一个 core_* 调用放到后台线程，避免几 GB 的包卡住界面。"""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn, self._args, self._kwargs = fn, args, kwargs

    def run(self) -> None:
        try:
            self.done.emit(self._fn(*self._args, **self._kwargs))
        except BundleError as e:
            self.failed.emit(str(e))
        except Exception as e:                                   # noqa: BLE001
            self.failed.emit(f"{type(e).__name__}: {e}")


class DropLineEdit(QLineEdit):
    """支持把文件 / 目录拖进来的输入框。"""

    dropped = Signal(str)

    def __init__(self, mode: str = "file", parent=None):
        super().__init__(parent)
        self.mode = mode
        self.setAcceptDrops(True)
        self.setClearButtonEnabled(True)

    def dragEnterEvent(self, ev):                                # noqa: N802
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dropEvent(self, ev):                                     # noqa: N802
        urls = ev.mimeData().urls()
        if urls:
            p = Path(urls[0].toLocalFile())
            self.setText(str(p if self.mode == "dir" else p))
            self.dropped.emit(str(p))
            ev.acceptProposedAction()


class PathRow(QWidget):
    """一行：标签 + 输入框 + 浏览按钮。"""

    def __init__(self, label: str, mode: str = "file", save: bool = False,
                 filter_: str = "Construct 3 资源包 (*.dat);;所有文件 (*)", parent=None):
        super().__init__(parent)
        self.mode, self.save, self.filter = mode, save, filter_
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel(label)
        self.label.setMinimumWidth(72)
        self.edit = DropLineEdit(mode)
        self.btn = QToolButton()
        self.btn.setText("浏览…")
        self.btn.setToolTip("选择文件" if mode == "file" else "选择目录")
        self.btn.clicked.connect(self.browse)
        lay.addWidget(self.label)
        lay.addWidget(self.edit, 1)
        lay.addWidget(self.btn)

    def path(self) -> Path | None:
        text = self.edit.text().strip().strip('"')
        return Path(text) if text else None

    def set_path(self, p: str | Path | None) -> None:
        self.edit.setText("" if p is None else str(p))

    def browse(self) -> None:
        cur = self.edit.text().strip()
        if self.mode == "dir":
            p = QFileDialog.getExistingDirectory(self, self.label.text(), cur or str(Path.home()))
            if p:
                self.set_path(p)
        elif self.save:
            p, _ = QFileDialog.getSaveFileName(self, self.label.text(), cur or "assets.new.dat", self.filter)
            if p:
                self.set_path(p)
        else:
            p, _ = QFileDialog.getOpenFileName(self, self.label.text(), cur or str(Path.home()), self.filter)
            if p:
                self.set_path(p)


class LogView(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(5000)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)
        self.setFont(mono)

    def add(self, text: str, kind: str = "info") -> None:
        color = {"info": "#1f2933", "ok": "#15803d", "warn": "#b45309", "error": "#b91c1c"}.get(kind, "#1f2933")
        for line in str(text).splitlines() or [""]:
            self.appendHtml(f'<span style="color:{color}">{html_escape(line)}</span>')

    def clear_log(self) -> None:
        self.clear()


def html_escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


class SortItem(QTableWidgetItem):
    """显示格式化文本（如 ``4.30 MB``），但按 UserRole 里的原始数值排序。"""

    def __init__(self, text: str, raw: int):
        super().__init__(text)
        self.setData(Qt.UserRole, raw)

    def __lt__(self, other):                                   # noqa: D105
        return self.data(Qt.UserRole) < other.data(Qt.UserRole)


class HeaderTipFilter(QObject):
    """给表头每一列显示 tooltip。

    这个 PySide6 版本的 QHeaderView 没有按列 tooltip 接口，QHelpEvent 的 Help
    类型也未暴露，悬停的 help 事件无法可靠构造/匹配。改为在表头 viewport 上
    截获鼠标移动事件，悬停 300ms 后按所在列显示 tooltip，离开时隐藏。
    """

    DELAY = 300  # 悬停多久后显示 tooltip（毫秒）

    def __init__(self, header: QHeaderView, tips: dict[int, str]):
        super().__init__(header)
        self._header = header
        self._tips = tips
        self._col = -1
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self.DELAY)
        self._timer.timeout.connect(self._show_tip)
        header.viewport().installEventFilter(self)

    def eventFilter(self, obj, event):                                  # noqa: N802
        if event.type() == QEvent.Type.MouseMove:
            col = self._header.logicalIndexAt(event.pos())
            tip = self._tips.get(col)
            if tip:
                if col != self._col:
                    QToolTip.hideText()
                    self._col = col
                self._timer.start()
            else:
                self._timer.stop()
                QToolTip.hideText()
                self._col = -1
            return False
        if event.type() == QEvent.Type.Leave:
            self._timer.stop()
            QToolTip.hideText()
            self._col = -1
            return False
        return super().eventFilter(obj, event)

    def _show_tip(self) -> None:
        tip = self._tips.get(self._col)
        if tip:
            QToolTip.showText(QCursor.pos(), tip)


class EntryTable(QTableWidget):
    """条目表：名字 / 偏移 / 大小 / size2 / 哈希。"""

    HEADERS = ["条目名", "偏移", "大小", "size2", "SHA-256"]

    def __init__(self, parent=None):
        super().__init__(0, len(self.HEADERS), parent)
        self.setHorizontalHeaderLabels(self.HEADERS)
        # 表头 tooltip：解释各列含义（用事件过滤器实现，可靠截获悬停的 Help 事件）
        hdr_tips = {
            0: "条目在包内的路径",
            1: "payload 内的偏移（字节）",
            2: "条目大小（字节，精确值）",
            3: "第二份大小字段：正常包与“大小”相同，压缩包可能不同",
            4: "条目内容的 SHA-256（点“计算所选哈希”生成）",
        }
        self._header_tip_filter = HeaderTipFilter(self.horizontalHeader(), hdr_tips)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(22)
        h = self.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 4):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.setSortingEnabled(True)
        self._rows: list[core.EntryRow] = []

    def set_entries(self, rows: list[core.EntryRow]) -> None:
        self._rows = rows
        self.setSortingEnabled(False)
        self.setRowCount(len(rows))
        for i, r in enumerate(rows):
            # 直接显示精确字节数；tooltip 附带单位的可读值，排序仍按原始字节数
            size2_disp = f"{r.size2:,}" if r.size2 is not None else "-"
            vals = [r.name, f"{r.offset:,}", f"{r.size:,}", size2_disp, r.sha256 or ""]
            for c, v in enumerate(vals):
                if c in (1, 2, 3):
                    raw = r.offset if c == 1 else (r.size if c == 2 else (r.size2 if r.size2 is not None else -1))
                    item = SortItem(v, raw)
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    if c in (2, 3):
                        unit = core.fmt_bytes(r.size if c == 2 else r.size2)
                        item.setToolTip(unit)
                else:
                    item = QTableWidgetItem(v)
                self.setItem(i, c, item)
        self.setSortingEnabled(True)

    def current_name(self) -> str | None:
        r = self.currentRow()
        if r < 0:
            return None
        item = self.item(r, 0)
        return item.text() if item else None

    def selected_names(self) -> list[str]:
        out = []
        for idx in self.selectionModel().selectedRows() if self.selectionModel() else []:
            it = self.item(idx.row(), 0)
            if it:
                out.append(it.text())
        return out

    def set_hashes(self, mapping: dict[str, str]) -> None:
        by_name = {r.name: r for r in self._rows}
        for r in range(self.rowCount()):
            it = self.item(r, 0)
            if it and it.text() in mapping:
                self.item(r, 4).setText(mapping[it.text()])
                row = by_name.get(it.text())
                if row is not None:
                    row.sha256 = mapping[it.text()]

    def filter(self, text: str) -> None:
        key = text.strip().lower()
        for r in range(self.rowCount()):
            it = self.item(r, 0)
            self.setRowHidden(r, bool(key) and (it is None or key not in it.text().lower()))


# ------------------------------------------------------------ main window ----
class MainWindow(QMainWindow):
    def __init__(self, initial: list[str] | None = None):
        super().__init__()
        self.settings = QSettings("c3dat", "c3dat")
        self.bundle = None
        self._task: Task | None = None
        self._busy = False
        self.setWindowTitle(f"{core.APP_TITLE} {APP_VERSION}")
        self.resize(1120, 760)
        self.setWindowIcon(app_icon())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_info_tab(), "信息")
        self.tabs.addTab(self._build_unpack_tab(), "拆包")
        self.tabs.addTab(self._build_pack_tab(), "打包")
        self.tabs.addTab(self._build_replace_tab(), "替换")
        self.tabs.addTab(self._build_verify_tab(), "校验")
        self.setCentralWidget(self.tabs)

        self.status = self.statusBar()
        self.bar = QProgressBar()
        self.bar.setMaximumWidth(180)
        self.bar.setMaximum(0)
        self.bar.setVisible(False)
        self.status.addPermanentWidget(self.bar)
        self.status.showMessage("就绪 —— 把 assets.dat 拖到任意路径框，或点击“打开”")

        self._build_menu()
        self._restore_state()
        if initial:
            p = Path(initial[0])
            if p.exists():
                self.load_file(str(p))

    # --------------------------------------------------------------- menu ----
    def _build_menu(self) -> None:
        m = self.menuBar()
        mf = m.addMenu("文件(&F)")
        a_open = QAction("打开资源包…", self, shortcut=QKeySequence.Open)
        a_open.triggered.connect(self.pick_file)
        mf.addAction(a_open)
        a_open_dir = QAction("打开拆包目录…", self, shortcut="Ctrl+Shift+O")
        a_open_dir.triggered.connect(self.pick_dir)
        mf.addAction(a_open_dir)
        mf.addSeparator()
        a_exit = QAction("退出", self, shortcut=QKeySequence.Quit)
        a_exit.triggered.connect(self.close)
        mf.addAction(a_exit)

        mt = m.addMenu("工具(&T)")
        a_up = QAction("检查格式兼容性…", self, shortcut="Ctrl+Shift+U")
        a_up.triggered.connect(self.check_updata)
        mt.addAction(a_up)
        a_cli = QAction("显示对应命令行…", self, shortcut="F2")
        a_cli.triggered.connect(self.show_cli_hint)
        mt.addAction(a_cli)
        mt.addSeparator()
        a_dir = QAction("打开工作目录", self)
        a_dir.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.getcwd())))
        mt.addAction(a_dir)

        mh = m.addMenu("帮助(&H)")
        a_about = QAction("关于", self)
        a_about.triggered.connect(self.show_about)
        mh.addAction(a_about)

        tb = self.addToolBar("主工具栏")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        tb.addAction(a_open)
        tb.addAction(a_open_dir)
        tb.addSeparator()
        tb.addAction(a_up)
        tb.addAction(a_cli)

    # --------------------------------------------------------------- info ----
    def _build_info_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)

        top = QGroupBox("资源包")
        tl = QVBoxLayout(top)
        self.info_path = PathRow("文件", "file")
        self.info_path.edit.dropped.connect(self.load_file)
        self.info_path.edit.returnPressed.connect(self.reload)
        tl.addWidget(self.info_path)
        row = QHBoxLayout()
        self.info_layout = QLineEdit()
        self.info_layout.setPlaceholderText("条目布局（留空 = 自动识别；例如 37,33,4,8,8,16,8,24,8）")
        self.info_layout.setClearButtonEnabled(True)
        self.btn_info = QPushButton("解析 / 刷新")
        self.btn_info.setDefault(True)
        self.btn_info.clicked.connect(self.reload)
        self.btn_hex = QPushButton("十六进制头")
        self.btn_hex.clicked.connect(self.show_hex)
        self.btn_export = QPushButton("导出 JSON")
        self.btn_export.clicked.connect(self.export_info_json)
        row.addWidget(QLabel("布局"))
        row.addWidget(self.info_layout, 1)
        row.addWidget(self.btn_info)
        row.addWidget(self.btn_hex)
        row.addWidget(self.btn_export)
        tl.addLayout(row)
        lay.addWidget(top)

        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.summary.setFixedHeight(230)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)
        self.summary.setFont(mono)
        self.summary.setPlaceholderText("解析结果摘要")
        ll.addWidget(self.summary)
        self.log = LogView()
        ll.addWidget(QLabel("日志"))
        ll.addWidget(self.log, 1)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        fr = QHBoxLayout()
        self.entry_filter = QLineEdit()
        self.entry_filter.setPlaceholderText("过滤条目名…")
        self.entry_filter.setClearButtonEnabled(True)
        self.entry_filter.textChanged.connect(lambda t: self.table.filter(t))
        self.entry_count = QLabel("0 个条目")
        btn_hash = QPushButton("计算所选哈希")
        btn_hash.clicked.connect(self.hash_selected)
        btn_save = QPushButton("导出所选条目…")
        btn_save.clicked.connect(self.extract_selected)
        fr.addWidget(self.entry_filter, 1)
        fr.addWidget(self.entry_count)
        fr.addWidget(btn_hash)
        fr.addWidget(btn_save)
        rl.addLayout(fr)
        self.entry_hint = QLabel(
            "大小 = 条目记录的大小（精确字节）；size2 = 条目里存的第二份大小，"
            "正常包与「大小」相同，压缩包可能不同。悬停表头可查看各列说明。")
        self.entry_hint.setStyleSheet("color: #6b7280; font-size: 11px;")
        self.entry_hint.setWordWrap(True)
        rl.addWidget(self.entry_hint)
        self.table = EntryTable()
        self.table.itemSelectionChanged.connect(self._selected_size)
        rl.addWidget(self.table, 1)
        self.sel_label = QLabel("")
        rl.addWidget(self.sel_label)

        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        split.setSizes([480, 720])
        lay.addWidget(split, 1)
        return w

    def _selected_size(self) -> None:
        names = self.table.selected_names()
        total = sum(r.size for r in self.table._rows if r.name in set(names))
        self.sel_label.setText(f"已选 {len(names)} 个，合计 {total:,} 字节（{fmt_size(total)}）" if names else "")

    def pick_file(self) -> None:
        p, _ = QFileDialog.getOpenFileName(self, "打开资源包", str(Path.home()),
                                           "Construct 3 资源包 (*.dat);;所有文件 (*)")
        if p:
            self.load_file(p)

    def pick_dir(self) -> None:
        p = QFileDialog.getExistingDirectory(self, "选择拆包目录", str(Path.home()))
        if p:
            self.load_dir(p)

    def load_file(self, path: str) -> None:
        self.info_path.set_path(path)
        self.tabs.setCurrentIndex(0)
        self.reload()

    def load_dir(self, path: str) -> None:
        """打开拆包目录：用 manifest.json 显示条目表并联动其它页。"""
        d = Path(path)
        mpath = d / "manifest.json"
        if not mpath.exists():
            QMessageBox.warning(self, "没有 manifest.json", f"{d}\n不是 c3dat 拆包目录（缺少 manifest.json）。")
            return
        self.reload_dir(d)

    def reload(self) -> None:
        p = self.info_path.path()
        if not p:
            self.log.add("请先选择资源包文件。", "warn")
            return
        if not p.exists():
            self.log.add(f"文件不存在：{p}", "error")
            return
        layout = self.info_layout.text().strip() or None
        self._run(core.core_info, p, layout, on_done=self._info_done)

    def _info_done(self, res: CommandResult) -> None:
        b: core.Bundle = res.data["bundle"]
        self.bundle = b
        self.info_layout.setPlaceholderText("条目布局（留空 = 自动识别） 当前：" + b.layout.spec())
        self.summary.setPlainText("\n".join(res.data["text"]))
        self.table.set_entries(core.bundle_rows(b))
        self.entry_count.setText(f"{b.count} 个条目")
        self.log.clear_log()
        self.log.add(f"解析成功：{b.path}  ({b.file_size:,} 字节，{fmt_size(b.file_size)}，{b.count} 个条目)", "ok")
        for w in b.warnings:
            self.log.add(f"警告：{w}", "warn")
        if not b.warnings:
            self.log.add("解析一致性检查全部通过（无 warning）。", "ok")
        self._sync_pages(b)
        self.status.showMessage(f"{b.path} —— 布局 {b.layout.spec()}，{b.count} 个条目，{b.file_size:,} 字节")

    def _sync_pages(self, b: core.Bundle) -> None:
        self.unpack_from.set_path(b.path)
        if not self.unpack_out.edit.text().strip():
            self.unpack_out.set_path(b.path.with_name(b.path.stem + "_unpacked"))
        self.replace_dat.set_path(b.path)
        if not self.replace_out.edit.text().strip():
            self.replace_out.set_path(b.path.with_name(b.path.stem + ".new.dat"))
        if not self.verify_a.edit.text().strip():
            self.verify_a.set_path(b.path)

    def reload_dir(self, d: Path) -> None:
        mpath = d / "manifest.json"
        try:
            manifest = json.loads(mpath.read_text(encoding="utf-8"))
        except Exception as e:                                   # noqa: BLE001
            self.log.add(f"manifest.json 读取失败：{e}", "error")
            return
        rows: list[core.EntryRow] = []
        for m in manifest.get("entries", []):
            path = core.safe_join(d, m["name"])
            size = path.stat().st_size if path.exists() else m.get("size", 0)
            rows.append(core.EntryRow(m["name"], m.get("offset", 0), size, m.get("size2")))
        self.bundle = None
        self.table.set_entries(rows)
        self.entry_count.setText(f"{len(rows)} 个条目")
        pack = Path(manifest.get("source") or "")
        lines = [
            f"拆包目录  : {d}",
            f"来源      : {manifest.get('source')}",
            f"条目      : {len(rows)}  count={manifest.get('count')}",
            f"条目布局  : {','.join(str(x) for x in (manifest.get('layout') or []))}",
            f"原始大小  : {manifest.get('file_size'):,} 字节（{fmt_size(manifest.get('file_size'))}）",
            f"payload   : 起点 {manifest.get('base')}，记录总长 {manifest.get('blob_total'):,} 字节"
            f"（{fmt_size(manifest.get('blob_total'))}）",
        ]
        for w in manifest.get("warnings") or []:
            lines.append(f"警告      : {w}")
        self.summary.setPlainText("\n".join(lines))
        self.tabs.setCurrentIndex(0)
        self.log.clear_log()
        self.log.add(f"已载入拆包目录：{d}", "ok")
        self.pack_dir.set_path(d)
        if not self.pack_out.edit.text().strip():
            name = pack.name if pack.name else "assets.new.dat"
            self.pack_out.set_path(Path(manifest.get("source") or "assets.dat").with_name(name))
        if pack.exists() and not self.verify_a.edit.text().strip():
            self.verify_a.set_path(pack)
        self.status.showMessage(f"拆包目录 {d} —— {len(rows)} 个条目")

    def show_hex(self) -> None:
        p = self.info_path.path()
        if not p:
            return
        try:
            res = core.core_dump_hex(p, 512)
        except BundleError as e:
            QMessageBox.critical(self, "读取失败", str(e))
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"十六进制头 — {p.name}")
        dlg.resize(720, 520)
        v = QVBoxLayout(dlg)
        view = LogView()
        view.setPlainText("\n".join(res.data["lines"]))
        hb = QDialogButtonBox(QDialogButtonBox.Close)
        hb.rejected.connect(dlg.reject)
        copy = QPushButton("复制")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(view.toPlainText()))
        hb.addButton(copy, QDialogButtonBox.ActionRole)
        v.addWidget(view, 1)
        v.addWidget(hb)
        dlg.exec()

    def export_info_json(self) -> None:
        if self.bundle is None:
            QMessageBox.information(self, "提示", "请先解析一个资源包。")
            return
        p, _ = QFileDialog.getSaveFileName(self, "导出 JSON", "info.json", "JSON (*.json)")
        if not p:
            return
        Path(p).write_text(json.dumps(core.info_json(self.bundle), ensure_ascii=False, indent=1),
                           encoding="utf-8")
        self.log.add(f"已导出：{p}", "ok")

    def hash_selected(self) -> None:
        if self.bundle is None:
            QMessageBox.information(self, "提示", "请先解析一个资源包。")
            return
        names = self.table.selected_names() or [r.name for r in self.table._rows]
        by = {e.name: e for e in self.bundle.entries}
        mapping = {}
        for n in names:
            e = by.get(n)
            if e is not None:
                mapping[n] = core.sha256_stream(self.bundle.path, self.bundle.base + e.offset, e.size)
        self.table.set_hashes(mapping)
        self.log.add(f"已计算 {len(mapping)} 个条目的 sha256。", "ok")

    def extract_selected(self) -> None:
        if self.bundle is None:
            QMessageBox.information(self, "提示", "请先解析一个资源包。")
            return
        names = self.table.selected_names()
        if not names:
            QMessageBox.information(self, "提示", "先在表格里选中要导出的条目（可多选）。")
            return
        d = QFileDialog.getExistingDirectory(self, "导出到目录", str(Path.home()))
        if not d:
            return
        root = Path(d)
        by = {e.name: e for e in self.bundle.entries}
        n = 0
        with self.bundle.path.open("rb") as src:
            for name in names:
                e = by.get(name)
                if e is None:
                    continue
                dst = core.safe_join(root, e.name)
                dst.parent.mkdir(parents=True, exist_ok=True)
                src.seek(self.bundle.base + e.offset)
                remaining = e.size
                with dst.open("wb") as fh:
                    while remaining:
                        chunk = src.read(min(1 << 20, remaining))
                        if not chunk:
                            break
                        fh.write(chunk)
                        remaining -= len(chunk)
                n += 1
        self.log.add(f"已导出 {n} 个条目到 {root}", "ok")

    # ------------------------------------------------------------- unpack ----
    def _build_unpack_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 10, 10, 10)
        g = QGroupBox("拆包（等同 unpack 子命令）")
        f = QFormLayout(g)
        self.unpack_from = PathRow("资源包", "file")
        self.unpack_out = PathRow("输出目录", "dir")
        self.unpack_layout = QLineEdit()
        self.unpack_layout.setPlaceholderText("强制布局，留空自动识别")
        self.unpack_layout.setClearButtonEnabled(True)
        self.unpack_force = QCheckBox("目录非空时清空覆盖（--force）")
        self.unpack_quiet = QCheckBox("不打印进度（-q）")
        self.unpack_btn = QPushButton("开始拆包")
        self.unpack_btn.clicked.connect(self.do_unpack)
        f.addRow(self.unpack_from)
        f.addRow(self.unpack_out)
        row = QHBoxLayout()
        row.addWidget(self.unpack_layout, 1)
        row.addWidget(self.unpack_quiet)
        f.addRow("布局", self._wrap(row))
        f.addRow("", self.unpack_force)
        f.addRow("", self.unpack_btn)
        v.addWidget(g)
        self.unpack_log = LogView()
        v.addWidget(QLabel("输出"))
        v.addWidget(self.unpack_log, 1)
        return w

    @staticmethod
    def _wrap(layout) -> QWidget:
        holder = QWidget()
        holder.setLayout(layout)
        layout.setContentsMargins(0, 0, 0, 0)
        return holder

    def do_unpack(self) -> None:
        src, out = self.unpack_from.path(), self.unpack_out.path()
        if not src or not out:
            QMessageBox.warning(self, "参数不完整", "请选择资源包和输出目录。")
            return
        if out.exists() and any(out.iterdir()) and not self.unpack_force.isChecked():
            ans = QMessageBox.question(
                self, "目录非空", f"{out}\n非空，是否清空后继续？\n（等同 --force）",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                return
            force = True
        else:
            force = self.unpack_force.isChecked()
        self.unpack_log.clear_log()
        self.unpack_log.add(f"拆包 {src} -> {out}", "info")
        self._run(core.core_unpack, src, out, force=force,
                  layout=self.unpack_layout.text().strip() or None,
                  quiet=self.unpack_quiet.isChecked(), on_done=self._unpack_done)

    def _unpack_done(self, res: CommandResult) -> None:
        m = res.data.get("manifest") or {}
        out = res.data["out"]
        self.unpack_log.add(f"完成：{out / 'manifest.json'}", "ok")
        self.unpack_log.add(f"解出 {len(m.get('entries', []))} 个文件，payload {m.get('blob_total'):,} 字节（{fmt_size(m.get('blob_total'))}）", "ok")
        for w in m.get("warnings", []):
            self.unpack_log.add(f"警告：{w}", "warn")
        self.status.showMessage(f"拆包完成：{out}")
        self.pack_dir.set_path(out)
        if self.pack_out.path() is None:
            self.pack_out.set_path(out.with_name("assets.new.dat"))

    # --------------------------------------------------------------- pack ----
    def _build_pack_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 10, 10, 10)
        g = QGroupBox("打包（等同 pack 子命令）")
        f = QFormLayout(g)
        self.pack_dir = PathRow("拆包目录", "dir")
        self.pack_out = PathRow("输出包", "file", save=True)
        self.pack_check = PathRow("对照包", "file")
        self.pack_check.edit.setPlaceholderText("可选：打包后与原始包对比（--check）")
        self.pack_sync = QCheckBox("size2 与 size 不同时也强制同步（--sync-size2）")
        self.pack_missing = QCheckBox("允许缺失文件（--allow-missing）")
        self.pack_extra = QCheckBox("允许目录里有多余文件（--allow-extra）")
        self.pack_hash = QCheckBox("对比时逐条目算 sha256（--hash，慢）")
        self.pack_force = QCheckBox("输出已存在时覆盖（--force）")
        self.pack_btn = QPushButton("开始打包")
        self.pack_btn.clicked.connect(self.do_pack)
        f.addRow(self.pack_dir)
        f.addRow(self.pack_out)
        f.addRow(self.pack_check)
        flags = QHBoxLayout()
        for cb in (self.pack_sync, self.pack_missing):
            flags.addWidget(cb)
        flags.addStretch(1)
        f.addRow("选项", self._wrap(flags))
        flags2 = QHBoxLayout()
        for cb in (self.pack_extra, self.pack_hash, self.pack_force):
            flags2.addWidget(cb)
        flags2.addStretch(1)
        f.addRow("", self._wrap(flags2))
        f.addRow("", self.pack_btn)
        v.addWidget(g)
        self.pack_log = LogView()
        v.addWidget(QLabel("输出"))
        v.addWidget(self.pack_log, 1)
        return w

    def do_pack(self) -> None:
        src, out = self.pack_dir.path(), self.pack_out.path()
        if not src or not out:
            QMessageBox.warning(self, "参数不完整", "请选择拆包目录和输出包路径。")
            return
        check = self.pack_check.path()
        self.pack_log.clear_log()
        self.pack_log.add(f"打包 {src} -> {out}", "info")
        self._run(core.core_pack, src, out, force=self.pack_force.isChecked(),
                  sync_size2=self.pack_sync.isChecked(), allow_missing=self.pack_missing.isChecked(),
                  allow_extra=self.pack_extra.isChecked(), check=check,
                  do_hash=self.pack_hash.isChecked(), on_done=self._pack_done)

    def _pack_done(self, res: CommandResult) -> None:
        b: core.Bundle = res.data["bundle"]
        self.pack_log.add(f"完成：{res.data['out']}  ({b.file_size:,} 字节，{fmt_size(b.file_size)}, "
                          f"{b.count} 个条目, payload {b.payload_total():,} 字节，{fmt_size(b.payload_total())})", "ok")
        for m in res.messages:
            self.pack_log.add(m, "warn" if m.startswith("提示") else "info")
        if "verify_text" in res.data:
            for line in res.data["verify_text"]:
                self.pack_log.add(line, "ok" if res.ok else "warn")
        self.status.showMessage(f"打包完成：{res.data['out']}")
        self.verify_b.set_path(res.data["out"])
        if self.pack_check.path() and self.verify_a.path() is None:
            self.verify_a.set_path(self.pack_check.path())

    # ------------------------------------------------------------ replace ----
    def _build_replace_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 10, 10, 10)
        g = QGroupBox("替换条目（等同 replace 子命令；其余 payload 原样流式拷贝）")
        f = QFormLayout(g)
        self.replace_dat = PathRow("资源包", "file")
        self.replace_dat.edit.dropped.connect(self._replace_src_dropped)
        self.replace_out = PathRow("输出包", "file", save=True)
        self.replace_check = PathRow("对照包", "file")
        self.replace_check.edit.setPlaceholderText("可选：完成后与原包对比（--check）")
        self.replace_layout = QLineEdit()
        self.replace_layout.setPlaceholderText("强制布局，留空自动识别")
        self.replace_layout.setClearButtonEnabled(True)
        f.addRow(self.replace_dat)
        f.addRow(self.replace_out)
        f.addRow(self.replace_check)
        f.addRow("布局", self.replace_layout)

        self.rep_table = QTableWidget(0, 2)
        self.rep_table.setHorizontalHeaderLabels(["条目名（包内）", "替换为文件"])
        self.rep_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.rep_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.rep_table.verticalHeader().setVisible(False)
        self.rep_table.verticalHeader().setDefaultSectionSize(24)
        f.addRow("替换表", self.rep_table)

        btns = QHBoxLayout()
        b_add = QPushButton("添加…")
        b_add.clicked.connect(self.add_replacement)
        b_del = QPushButton("删除所选")
        b_del.clicked.connect(self.del_replacement)
        b_from_sel = QPushButton("从条目表添加所选")
        b_from_sel.clicked.connect(self.add_from_selection)
        b_clear = QPushButton("清空")
        b_clear.clicked.connect(lambda: self.rep_table.setRowCount(0))
        for b in (b_add, b_del, b_from_sel, b_clear):
            btns.addWidget(b)
        btns.addStretch(1)
        f.addRow("", self._wrap(btns))

        row = QHBoxLayout()
        self.replace_hash = QCheckBox("对比时逐条目算 sha256（--hash）")
        self.replace_force = QCheckBox("输出已存在时覆盖（--force）")
        self.replace_btn = QPushButton("开始替换")
        self.replace_btn.clicked.connect(self.do_replace)
        row.addWidget(self.replace_hash)
        row.addWidget(self.replace_force)
        row.addStretch(1)
        row.addWidget(self.replace_btn)
        f.addRow("", self._wrap(row))
        v.addWidget(g)
        self.replace_log = LogView()
        v.addWidget(QLabel("输出"))
        v.addWidget(self.replace_log, 1)
        return w

    def _replace_src_dropped(self, path: str) -> None:
        try:
            b = core.parse_bundle(path, core._layout_or_none(self.replace_layout.text().strip() or None))
        except BundleError as e:
            self.replace_log.add(f"解析失败：{e}", "error")
            return
        self.replace_log.add(f"已载入 {b.path}（{b.count} 个条目），双击“条目名”列可以选包内条目。", "ok")
        self._replace_entries = [e.name for e in b.entries]
        self.replace_dat.set_path(path)
        if not self.replace_out.edit.text().strip():
            self.replace_out.set_path(Path(path).with_name(Path(path).stem + ".new.dat"))

    def add_replacement(self) -> None:
        names = getattr(self, "_replace_entries", None)
        if names is None and self.replace_dat.path():
            try:
                b = core.parse_bundle(self.replace_dat.path(),
                                      core._layout_or_none(self.replace_layout.text().strip() or None))
                names = [e.name for e in b.entries]
                self._replace_entries = names
            except BundleError:
                names = None
        name = None
        if names:
            dlg = QDialog(self)
            dlg.setWindowTitle("选择包内条目")
            vv = QVBoxLayout(dlg)
            cb = QComboBox()
            cb.setEditable(True)
            cb.addItems(names)
            vv.addWidget(QLabel("包内条目名："))
            vv.addWidget(cb)
            bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            bb.accepted.connect(dlg.accept)
            bb.rejected.connect(dlg.reject)
            vv.addWidget(bb)
            if dlg.exec() != QDialog.Accepted:
                return
            name = cb.currentText().strip()
        if name is None:
            return
        f, _ = QFileDialog.getOpenFileName(self, f"替换文件 — {name}", str(Path.home()), "所有文件 (*)")
        if f:
            self._add_rep_row(name, f)

    def _add_rep_row(self, name: str, file: str) -> None:
        for r in range(self.rep_table.rowCount()):
            if self.rep_table.item(r, 0).text() == name:
                self.rep_table.item(r, 1).setText(file)
                return
        r = self.rep_table.rowCount()
        self.rep_table.insertRow(r)
        self.rep_table.setItem(r, 0, QTableWidgetItem(name))
        self.rep_table.setItem(r, 1, QTableWidgetItem(file))

    def add_from_selection(self) -> None:
        if self.bundle is None:
            QMessageBox.information(self, "提示", "先在「信息」页解析资源包。")
            return
        names = self.table.selected_names()
        if not names:
            QMessageBox.information(self, "提示", "先在「信息」页的条目表里选中条目。")
            return
        for n in names:
            f, _ = QFileDialog.getOpenFileName(self, f"选择替换文件 — {n}", str(Path.home()), "所有文件 (*)")
            if not f:
                continue
            self._add_rep_row(n, f)
        self.replace_dat.set_path(self.bundle.path)
        self.tabs.setCurrentIndex(3)

    def del_replacement(self) -> None:
        for r in sorted({i.row() for i in self.rep_table.selectedIndexes()}, reverse=True):
            self.rep_table.removeRow(r)

    def do_replace(self) -> None:
        dat, out = self.replace_dat.path(), self.replace_out.path()
        if not dat or not out:
            QMessageBox.warning(self, "参数不完整", "请选择资源包和输出包。")
            return
        sets = []
        for r in range(self.rep_table.rowCount()):
            name = self.rep_table.item(r, 0).text().strip()
            file = self.rep_table.item(r, 1).text().strip()
            sets.append(f"{name}={file}")
        if not sets:
            QMessageBox.warning(self, "没有替换项", "至少添加一行「条目名 → 替换文件」。")
            return
        self.replace_log.clear_log()
        self.replace_log.add(f"替换 {len(sets)} 个条目：{dat} -> {out}", "info")
        self._run(core.core_replace, dat, out, sets, force=self.replace_force.isChecked(),
                  layout=self.replace_layout.text().strip() or None,
                  check=self.replace_check.path(), do_hash=self.replace_hash.isChecked(),
                  on_done=self._replace_done)

    def _replace_done(self, res: CommandResult) -> None:
        b: core.Bundle = res.data["bundle"]
        self.replace_log.add(f"完成：{res.data['out']}  ({b.file_size:,} 字节，{fmt_size(b.file_size)})", "ok")
        for m in res.messages:
            self.replace_log.add(m, "info")
        if "verify_text" in res.data:
            for line in res.data["verify_text"]:
                self.replace_log.add(line, "ok" if res.ok else "warn")
        self.status.showMessage(f"替换完成：{res.data['out']}")
        self.verify_b.set_path(res.data["out"])
        if self.verify_a.path() is None:
            self.verify_a.set_path(res.data["dat"] if "dat" in res.data else self.replace_dat.path())

    # ------------------------------------------------------------- verify ----
    def _build_verify_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 10, 10, 10)
        g = QGroupBox("对比两个包（等同 verify 子命令）")
        f = QFormLayout(g)
        self.verify_a = PathRow("包 A", "file")
        self.verify_b = PathRow("包 B", "file")
        self.verify_layout = QLineEdit()
        self.verify_layout.setPlaceholderText("强制布局，留空自动识别")
        self.verify_layout.setClearButtonEnabled(True)
        self.verify_hash = QCheckBox("逐条目比较 sha256（--hash，慢但可靠）")
        self.verify_btn = QPushButton("开始对比")
        self.verify_btn.clicked.connect(self.do_verify)
        f.addRow(self.verify_a)
        f.addRow(self.verify_b)
        row = QHBoxLayout()
        row.addWidget(self.verify_layout, 1)
        row.addWidget(self.verify_hash)
        row.addWidget(self.verify_btn)
        f.addRow("布局", self._wrap(row))
        v.addWidget(g)
        self.verify_log = LogView()
        v.addWidget(QLabel("结果"))
        v.addWidget(self.verify_log, 1)
        return w

    def do_verify(self) -> None:
        a, b = self.verify_a.path(), self.verify_b.path()
        if not a or not b:
            QMessageBox.warning(self, "参数不完整", "请选择要对比的两个包。")
            return
        self.verify_log.clear_log()
        self._run(core.core_verify, a, b, do_hash=self.verify_hash.isChecked(),
                  layout=self.verify_layout.text().strip() or None, on_done=self._verify_done)

    def _verify_done(self, res: CommandResult) -> None:
        for line in res.data["verify_text"]:
            self.verify_log.add(line, "ok" if res.ok else "warn")
        self.status.showMessage("对比完成" + ("，条目列表一致" if res.ok else "，条目列表不同"))

    # ------------------------------------------------------------- updata ----
    def check_updata(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("检查格式兼容性（updata）")
        dlg.resize(680, 520)
        v = QVBoxLayout(dlg)
        row = QHBoxLayout()
        row.addWidget(QLabel("基准样本目录"))
        fx = QLineEdit(str(core.DEFAULT_FIXTURE))
        fx.setClearButtonEnabled(True)
        btn = QToolButton()
        btn.setText("…")
        btn.clicked.connect(lambda: fx.setText(QFileDialog.getExistingDirectory(dlg, "选择基准目录", fx.text()) or fx.text()))
        remote = QCheckBox("同时探测远端最新版本（--remote）")
        base = QSpinBox()
        base.setRange(0, 99999)
        base.setValue(506)
        base.setPrefix("基准 r")
        run = QPushButton("开始检查")
        row.addWidget(fx, 1)
        row.addWidget(btn)
        row.addWidget(remote)
        row.addWidget(base)
        row.addWidget(run)
        v.addLayout(row)

        regen_row = QHBoxLayout()
        regen_row.addWidget(QLabel("重新生成基准样本"))
        regen_src = QLineEdit()
        regen_src.setPlaceholderText("选一个用当前版本导出的 assets.dat（≥ 目录区即可）")
        regen_src.setClearButtonEnabled(True)
        b_pick = QToolButton()
        b_pick.setText("…")
        b_pick.clicked.connect(lambda: regen_src.setText(
            QFileDialog.getOpenFileName(dlg, "选择资源包", str(Path.home()),
                                        "Construct 3 资源包 (*.dat);;所有文件 (*)")[0] or regen_src.text()))
        b_gen = QPushButton("生成")
        regen_row.addWidget(regen_src, 1)
        regen_row.addWidget(b_pick)
        regen_row.addWidget(b_gen)
        v.addLayout(regen_row)

        view = LogView()
        view.setPlainText("点“开始检查”会用基准样本跑一遍解析，并和基准 manifest 比对。\n"
                          "OK = 完全一致；WARN = 有新 warning 或远端有更新；FAIL = 布局/条目数/解析结果不一致。\n"
                          "（CLI：python c3dat.py updata [--remote] [--baseline-version N]）")
        v.addWidget(view, 1)
        hb = QDialogButtonBox(QDialogButtonBox.Close)
        hb.rejected.connect(dlg.reject)
        v.addWidget(hb)

        def do():
            run.setEnabled(False)
            task = Task(core.core_updata, fx.text().strip() or None,
                        remote=remote.isChecked(), baseline_version=base.value() or None)

            def ok(res):
                view.clear_log()
                for line in res.data.get("text") or res.messages:
                    kind = "error" if line.startswith("FAIL") else ("warn" if "warning" in line else "info")
                    if line.startswith("结论"):
                        kind = {"OK": "ok", "WARN": "warn", "FAIL": "error"}[res.data["level"]]
                    view.add(line, kind)
                run.setEnabled(True)

            def bad(msg):
                view.add(f"检查失败：{msg}", "error")
                run.setEnabled(True)

            task.done.connect(ok)
            task.failed.connect(bad)
            task.start()

        def gen():
            src = regen_src.text().strip().strip('"')
            if not src or not Path(src).exists():
                QMessageBox.warning(dlg, "没有文件", "请先选择一个资源包。")
                return
            b_gen.setEnabled(False)
            view.add(f"正在从 {src} 生成基准样本…", "info")
            task = Task(core.make_fixture, src, fx.text().strip() or core.DEFAULT_FIXTURE)

            def ok(info):
                view.add(f"已生成：{info['dat']}（{info['manifest']['count']} 个条目）", "ok")
                r = info.get("remote") or {}
                if r.get("remote_ok"):
                    base.setValue(int(r["latest"]))
                    view.add(f"远端最新版本 r{r['latest']}，已填入基准版本号。", "ok")
                b_gen.setEnabled(True)

            def bad(msg):
                view.add(f"生成失败：{msg}", "error")
                b_gen.setEnabled(True)

            task.done.connect(ok)
            task.failed.connect(bad)
            task.start()

        run.clicked.connect(do)
        b_gen.clicked.connect(gen)
        dlg.exec()

    # ---------------------------------------------------------------- misc ----
    def show_cli_hint(self) -> None:
        cur = self.tabs.currentIndex()
        b = self.bundle.path if self.bundle else self.info_path.edit.text() or "assets.dat"
        hints = {
            0: f"python c3dat.py info \"{b}\"",
            1: f"python c3dat.py unpack \"{self.unpack_from.edit.text() or b}\" -o \"{self.unpack_out.edit.text() or 'extracted'}\"",
            2: f"python c3dat.py pack \"{self.pack_dir.edit.text() or 'extracted'}\" -o \"{self.pack_out.edit.text() or 'assets.new.dat'}\"",
            3: "python c3dat.py replace \"assets.dat\" -o \"assets.new.dat\" --set index.html=new.html",
            4: f"python c3dat.py verify \"{self.verify_a.edit.text() or 'a.dat'}\" \"{self.verify_b.edit.text() or 'b.dat'}\"",
        }
        QMessageBox.information(self, "命令行等价写法",
                                "当前页面对应的命令行：\n\n" + hints.get(cur, "python c3dat.py --help")
                                + "\n\nGUI 与 CLI 调用的是同一套 core 函数，参数含义完全一致。")

    def show_about(self) -> None:
        QMessageBox.about(
            self, "关于",
            f"<b>{core.APP_TITLE}</b> {APP_VERSION}<br>"
            "通用 Construct 3 资源包（assets.dat）拆包 / 打包 / 替换 / 校验<br><br>"
            "命令行与图形界面共用同一套核心函数，功能一一对应。<br>"
            "<code>python c3dat.py --help</code> 查看所有子命令。")

    # ------------------------------------------------------------ plumbing ----
    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.bar.setVisible(busy)
        for w in (self.btn_info, self.unpack_btn, self.pack_btn, self.replace_btn, self.verify_btn):
            w.setEnabled(not busy)
        QApplication.setOverrideCursor(Qt.BusyCursor) if busy else QApplication.restoreOverrideCursor()

    def _run(self, fn, *args, on_done=None, **kwargs) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.status.showMessage("处理中…")
        task = Task(fn, *args, **kwargs)
        self._task = task

        def done(res):
            self._set_busy(False)
            try:
                on_done(res) if on_done else None
            finally:
                if not res.ok and res.messages and res.data.get("reason"):
                    QMessageBox.warning(self, "无法继续", res.messages[0])
            self.status.showMessage("就绪")

        def failed(msg):
            self._set_busy(False)
            self.status.showMessage("失败")
            self.log.add(f"错误：{msg}", "error")
            for view in (getattr(self, "unpack_log", None), getattr(self, "pack_log", None),
                         getattr(self, "replace_log", None), getattr(self, "verify_log", None)):
                if view is not None and view is not self.log:
                    view.add(f"错误：{msg}", "error")
            QMessageBox.critical(self, "出错了", msg)

        task.done.connect(done)
        task.failed.connect(failed)
        task.start()

    def _restore_state(self) -> None:
        geo = self.settings.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        last = self.settings.value("last_file")
        if last and Path(last).exists() and not self.info_path.edit.text():
            self.info_path.set_path(last)

    def closeEvent(self, ev):                                    # noqa: N802
        if self._busy and self._task is not None:
            QMessageBox.information(self, "还在处理", "当前有任务在跑，完成后再关闭窗口。")
            ev.ignore()
            return
        self.settings.setValue("geometry", self.saveGeometry())
        if self.bundle is not None:
            self.settings.setValue("last_file", str(self.bundle.path))
        super().closeEvent(ev)


def main(argv: list[str] | None = None) -> int:
    argv = list(argv or [])
    app = QApplication.instance() or QApplication(sys.argv[:1] + argv)
    app.setApplicationName("c3dat")
    app.setApplicationDisplayName(core.APP_TITLE)
    app.setOrganizationName("c3dat")
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    win = MainWindow(initial=[a for a in argv if not a.startswith("-")])
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
