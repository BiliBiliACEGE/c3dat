#!/usr/bin/env python3
"""c3dat.py — 通用 Construct 3 资源包（assets.dat）拆包 / 打包工具。

支持任意用 `c3ab` + `fdir` 格式导出的 Construct 3 游戏：
自动识别头部字段、目录条目布局、blob 段总长度字段，不依赖某个具体游戏。

同一份代码既是命令行工具，也是图形界面：不带子命令直接运行（或带 ``--gui``）即打开
PySide6 图形界面，带子命令就是纯命令行。两种方式调用的是同一套核心函数，行为完全一致。

命令行用法::

    # 看包结构（自动识别布局）
    python c3dat.py info assets.dat

    # 拆包：解出所有文件 + manifest.json（记录条目顺序与原始字节）
    python c3dat.py unpack assets.dat -o extracted

    # 打包：从拆包目录 + manifest 原样重建（字节级一致）
    python c3dat.py pack extracted -o assets.new.dat

    # 只替换其中几个文件（不用整包拆开），其余 payload 原样流式拷贝
    python c3dat.py replace assets.dat -o assets.new.dat --set index.html=new_index.html

    # 校验：对比两个包，列出哪些条目变了
    python c3dat.py verify assets.dat.new assets.dat --hash

    # 格式兼容性自检（基准样本回归门禁，可选探测远端版本）
    python c3dat.py updata --remote

    # 打开图形界面（等价于不带参数直接双击运行）
    python c3dat.py --gui

设计要点
--------
* 目录条目里通常把大小存了两份（stored size / size2），打包时会同时更新；
  若两份不相等（压缩包），默认保留 size2，可用 --sync-size2 强制同步。
* blob 段头里存着整包 payload 总长度，打包时按实际总量重写。
* 条目前缀里的未知字段按原字节保留，只改 offset / size / size2。
* 全程流式处理，几百 MB 到几 GB 的包都不会一次性读进内存。
* GUI 与 CLI 共用 ``core_*`` 函数：GUI 只是把参数原样交给这些函数并渲染返回结构。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Callable, Iterable

MAGIC = b"c3ab"
DIR_MARK = b"fdir"
BLOB_MARK = b"blob"
STUB_BYTES = 8                          # 基准样本里每个 payload 只放几个字节，避免占仓库体积


APP_NAME = "c3dat"
APP_TITLE = "Construct 3 资源包工具"
APP_VERSION = "1.0.2"


def fmt_bytes(n: int | None) -> str:
    """把字节数格式化成带单位的可读文本，如 ``4.30 MB``。"""
    if n is None:
        return "-"
    units = ["B", "KB", "MB", "GB", "TB"]
    v = float(n)
    for u in units:
        if v < 1024 or u == units[-1]:
            return f"{int(v)} B" if u == "B" else f"{v:.2f} {u}"
        v /= 1024
    return f"{n} B"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """程序所在目录：源码运行时是脚本目录，PyInstaller 打包后是 exe 所在目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def attach_console() -> bool:
    """打包成 --windowed 的 exe 默认没有控制台；带子命令运行时把输出接回父控制台，
    这样 `c3dat.exe info x.dat` 依然能在终端里看到结果。"""
    if not is_frozen() or sys.platform != "win32":
        return True
    try:
        import ctypes
        import io
        if not ctypes.windll.kernel32.AttachConsole(-1):     # ATTACH_PARENT_PROCESS
            return False
        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        enc = "utf-8" if cp == 65001 else f"cp{cp}"
        sys.stdout = io.TextIOWrapper(open("CONOUT$", "wb", buffering=0), encoding=enc,
                                      errors="replace", line_buffering=True)
        sys.stderr = io.TextIOWrapper(open("CONOUT$", "wb", buffering=0), encoding=enc,
                                      errors="replace", line_buffering=True)
        return True
    except Exception:                                        # noqa: BLE001
        return False



# ---------------------------------------------------------------- layouts ----
@dataclass
class EntryLayout:
    """目录条目的字节布局。"""

    prefix_len: int          # 固定前缀总长度（含 name_len 字段）
    name_len_off: int        # name_len 字段在条目内的偏移
    name_len_size: int       # name_len 字段字节数（2 或 4）
    offset_off: int
    offset_size: int
    size_off: int
    size_size: int
    size2_off: int | None = None
    size2_size: int = 8

    def label(self) -> str:
        return (f"prefix={self.prefix_len} nameLen@{self.name_len_off}:{self.name_len_size} "
                f"off@{self.offset_off}:{self.offset_size} size@{self.size_off}:{self.size_size}"
                + (f" size2@{self.size2_off}:{self.size2_size}" if self.size2_off is not None else ""))

    def key(self) -> tuple:
        return (self.prefix_len, self.name_len_off, self.name_len_size, self.offset_off,
                self.offset_size, self.size_off, self.size_size, self.size2_off, self.size2_size)

    def as_list(self) -> list:
        return list(self.key())

    def spec(self) -> str:
        """CLI / GUI 输入框使用的 8~9 个数字写法。"""
        if self.size2_off is None:
            return ",".join(str(x) for x in self.key()[:7])
        return ",".join(str(x) for x in self.key())


# 已知 / 可能的布局，按“最可能”的顺序尝试，用校验挑第一个能完整走通的。
CANDIDATE_LAYOUTS: list[EntryLayout] = [
    # 本格式：8 未知 + 8 offset + 8 size + 8 size2 + 1 未知 + 4 nameLen = 37
    EntryLayout(37, 33, 4, 8, 8, 16, 8, 24, 8),
    # 同上但 nameLen 是 2 字节
    EntryLayout(35, 33, 2, 8, 8, 16, 8, 24, 8),
    # 少 1 字节未知字段
    EntryLayout(36, 32, 4, 8, 8, 16, 8, 24, 8),
    EntryLayout(36, 32, 2, 8, 8, 16, 8, 24, 8),
    # 只有一份 size：8 未知 + 8 offset + 8 size + 4 nameLen = 28
    EntryLayout(28, 24, 4, 8, 8, 16, 8, None, 8),
    # 32 位字段：4 未知 + 4 offset + 4 size + 4 size2 + 4 nameLen = 20
    EntryLayout(20, 16, 4, 4, 4, 8, 4, 12, 4),
    # 32 位、单份 size
    EntryLayout(16, 12, 4, 4, 4, 8, 4, None, 4),
]


@dataclass
class Entry:
    name: str
    offset: int
    size: int
    size2: int | None
    prefix: bytes

    def patched(self, layout: EntryLayout, offset: int, size: int, size2: int | None) -> bytes:
        buf = bytearray(self.prefix)
        struct.pack_into(f">{'Q' if layout.offset_size == 8 else 'I'}",
                         buf, layout.offset_off, offset)
        struct.pack_into(f">{'Q' if layout.size_size == 8 else 'I'}",
                         buf, layout.size_off, size)
        if layout.size2_off is not None and size2 is not None:
            struct.pack_into(f">{'Q' if layout.size2_size == 8 else 'I'}",
                             buf, layout.size2_off, size2)
        return bytes(buf)


@dataclass
class Bundle:
    path: Path
    file_size: int
    head: bytes                       # head_len 字节
    dir_len_off: int
    dir_len: int
    count_off: int
    count: int
    directory: bytes                  # 条目区（不含 count 字段）
    blob_header: bytes
    blob_total: int | None
    blob_total_off_in_header: int
    entries: list[Entry]
    layout: EntryLayout
    base: int = 0                     # payload 起始偏移
    warnings: list[str] = field(default_factory=list)

    def payload_total(self) -> int:
        return sum(e.size for e in self.entries)


# ------------------------------------------------------------------ parse ----
class BundleError(RuntimeError):
    pass


def _try_parse_dir(directory: bytes, count: int, layout: EntryLayout,
                   payload_len: int) -> list[Entry] | None:
    entries: list[Entry] = []
    p = 0
    names: set[str] = set()
    for _ in range(count):
        if p + layout.prefix_len > len(directory):
            return None
        prefix = directory[p:p + layout.prefix_len]
        nl_fmt = f">{'H' if layout.name_len_size == 2 else 'I'}"
        nl = struct.unpack_from(nl_fmt, prefix, layout.name_len_off)[0]
        start = p + layout.prefix_len
        end = start + nl
        if nl == 0 or end > len(directory):
            return None
        raw_name = directory[start:end]
        try:
            name = raw_name.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if not name or any(ord(ch) < 0x20 for ch in name) or "\\" in name or ":." in name:
            return None
        if name in names:
            return None
        names.add(name)
        off = int.from_bytes(prefix[layout.offset_off:layout.offset_off + layout.offset_size], "big")
        size = int.from_bytes(prefix[layout.size_off:layout.size_off + layout.size_size], "big")
        size2 = None
        if layout.size2_off is not None:
            size2 = int.from_bytes(prefix[layout.size2_off:layout.size2_off + layout.size2_size], "big")
        if off + size > payload_len:
            return None
        entries.append(Entry(name, off, size, size2, prefix))
        p = end
    if p != len(directory):
        return None
    return entries


def parse_bundle(path: str | Path, layout: EntryLayout | None = None) -> Bundle:
    path = Path(path)
    size = path.stat().st_size
    with path.open("rb") as f:
        head_probe = f.read(256)
        if head_probe[:4] != MAGIC:
            raise BundleError(f"{path} 不是 c3ab 资源包（开头是 {head_probe[:4]!r}）")
        dir_mark_pos = head_probe.find(DIR_MARK, 4, 64)
        if dir_mark_pos < 0:
            raise BundleError("找不到 fdir 标记（可能是别的导出格式）")
        dir_len_off = dir_mark_pos + 4
        count_off = dir_len_off + 8
        head_len = count_off + 4
        f.seek(dir_len_off)
        dir_len = int.from_bytes(f.read(8), "big")
        count = int.from_bytes(f.read(4), "big")

        entries_len = dir_len - 4
        if entries_len <= 0:
            raise BundleError(f"目录长度异常：dir_len={dir_len}")
        f.seek(head_len)
        directory = f.read(entries_len)
        if len(directory) != entries_len:
            raise BundleError("目录区被截断（文件不完整？）")

        dir_end = head_len + entries_len
        f.seek(dir_end)
        blob_probe = f.read(32)
        if blob_probe[:4] != BLOB_MARK:
            raise BundleError(f"目录后面没有 blob 段（读到 {blob_probe[:4]!r}）")

    # blob 段：'blob' + 4 字节未知 + uint64 总长，或者 'blob' + uint32 总长；用总量自洽来判定
    variants = [(12, 8), (8, 4)]          # (blob_header_len, total_field_size)
    chosen_blob = None
    for blob_len, total_size in variants:
        if dir_end + blob_len > size:
            continue
        base = dir_end + blob_len
        payload_len = size - base
        with path.open("rb") as f:
            f.seek(dir_end)
            blob_header = f.read(blob_len)
        total_off = blob_len - total_size
        total = int.from_bytes(blob_header[total_off:blob_len], "big")
        if total == payload_len:
            chosen_blob = (blob_header, total, total_off, base, payload_len)
            break
    if chosen_blob is None:
        # 兜底：按 12 字节 blob 头解析，总长度字段置空
        base = dir_end + 12
        payload_len = size - base
        with path.open("rb") as f:
            f.seek(dir_end)
            blob_header = f.read(12)
        total = int.from_bytes(blob_header[4:12], "big")
        chosen_blob = (blob_header, None, 4, base, payload_len)

    blob_header, blob_total, blob_total_off, base, payload_len = chosen_blob

    entries: list[Entry] | None = None
    layout_used: EntryLayout | None = None
    for cand in ([layout] if layout is not None else CANDIDATE_LAYOUTS):
        got = _try_parse_dir(directory, count, cand, payload_len)
        if got is not None:
            entries, layout_used = got, cand
            break
    if entries is None or layout_used is None:
        raise BundleError(
            "目录条目布局无法识别。可以先用 `dump-hex` 看一下目录头部，"
            "再用 --layout 指定（例如 --layout 37,33,4,8,8,16,8,24,8）")

    bundle = Bundle(
        path=path,
        file_size=size,
        head=path.read_bytes()[:head_len],
        dir_len_off=dir_len_off,
        dir_len=dir_len,
        count_off=count_off,
        count=count,
        directory=directory,
        blob_header=blob_header,
        blob_total=blob_total,
        blob_total_off_in_header=blob_total_off,
        entries=entries,
        layout=layout_used,
        base=base,
    )
    _check_consistency(bundle)
    return bundle


def _check_consistency(b: Bundle) -> None:
    # offset 是否连续、是否首尾相接
    ordered = sorted(b.entries, key=lambda e: e.offset)
    pos = 0
    gaps = 0
    for e in ordered:
        if e.offset != pos:
            gaps += 1
        pos = max(pos, e.offset + e.size)
    if gaps:
        b.warnings.append(f"{gaps} 个条目的 payload 偏移不连续（可能有对齐填充或重复使用）")
    if pos != b.payload_total():
        b.warnings.append(f"payload 覆盖 {fmt_bytes(pos)}（{pos} 字节），但条目大小合计 "
                          f"{fmt_bytes(b.payload_total())}（{b.payload_total()} 字节）")
    if b.blob_total is None:
        b.warnings.append("blob 段总长度字段未能自洽识别，打包时将不更新它")
    dups = sum(1 for e in b.entries if e.size2 is not None and e.size2 == e.size)
    if dups and dups != len(b.entries):
        b.warnings.append(f"注意：只有 {dups}/{len(b.entries)} 个条目满足 size==size2（可能混合了压缩与未压缩）")


def load_layout_arg(text: str) -> EntryLayout:
    try:
        parts = [int(x) for x in str(text).replace(" ", "").split(",")]
    except ValueError:
        raise BundleError(f"布局写法有误：{text!r}（需要逗号分隔的整数）")
    if len(parts) not in (8, 9):
        raise BundleError(
            "layout 需要 8 或 9 个数字：prefix,nameLenOff,nameLenSize,off,offSize,size,sizeSize[,size2,size2Size]")
    if any(n < 0 for n in parts):
        raise BundleError("layout 里的数字不能为负")
    if len(parts) == 8:
        return EntryLayout(parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], parts[6], None, 8)
    return EntryLayout(parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], parts[6], parts[7], parts[8])


def _layout_or_none(text: str | None) -> EntryLayout | None:
    if not text:
        return None
    return load_layout_arg(text)


# ------------------------------------------------------------- unpack/pack ----
def safe_join(root: Path, name: str) -> Path:
    p = (root / name).resolve()
    root_r = root.resolve()
    if root_r != p and root_r not in p.parents:
        raise BundleError(f"条目名越界：{name!r}")
    return p


def unpack(bundle: Bundle, out_dir: Path, progress: bool = True, stub: int = 0) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    with bundle.path.open("rb") as src:
        for i, e in enumerate(bundle.entries, 1):
            dst = safe_join(out_dir, e.name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.seek(bundle.base + e.offset)
            remaining = e.size
            if stub:
                # 基准样本模式：每个条目只写固定字节，不读真实 payload
                with dst.open("wb") as fh:
                    fh.write(b"\0" * min(stub, remaining))
            else:
                with dst.open("wb") as fh:
                    while remaining:
                        chunk = src.read(min(1 << 20, remaining))
                        if not chunk:
                            raise BundleError(f"{e.name} 数据被截断")
                        fh.write(chunk)
                        remaining -= len(chunk)
            if progress and (i % 50 == 0 or i == len(bundle.entries)):
                print(f"  解出 {i}/{len(bundle.entries)}", file=sys.stderr)
    manifest = build_manifest(bundle)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                                          encoding="utf-8")
    return manifest


def build_manifest(bundle: Bundle, source: str | None = None) -> dict:
    """把包结构序列化成 manifest.json 的内容（unpack 与 GUI 共用）。"""
    return {
        "tool": "c3dat.py",
        "source": source if source is not None else str(bundle.path),
        "file_size": bundle.file_size,
        "head_hex": bundle.head.hex(),
        "dir_len_off": bundle.dir_len_off,
        "dir_len": bundle.dir_len,
        "count_off": bundle.count_off,
        "count": bundle.count,
        "directory_hex": bundle.directory.hex(),
        "blob_header_hex": bundle.blob_header.hex(),
        "blob_total": bundle.blob_total,
        "blob_total_off": bundle.blob_total_off_in_header,
        "base": bundle.base,
        "layout": bundle.layout.as_list(),
        "entries": [
            {"name": e.name, "offset": e.offset, "size": e.size, "size2": e.size2,
             "prefix_hex": e.prefix.hex()}
            for e in bundle.entries
        ],
        "warnings": list(bundle.warnings),
    }


def _layout_from_manifest(manifest: dict) -> EntryLayout:
    lay = manifest.get("layout") or []
    if len(lay) == 9:
        return EntryLayout(*lay)
    if len(lay) == 8:
        return EntryLayout(lay[0], lay[1], lay[2], lay[3], lay[4], lay[5], lay[6], None, 8)
    raise BundleError("manifest.json 里没有可用的 layout")


def pack_dir(src_dir: Path, out_path: Path, *, sync_size2: bool = False,
             allow_missing: bool = False, allow_extra: bool = False,
             progress: bool = True) -> tuple[Bundle, list[str]]:
    manifest_path = src_dir / "manifest.json"
    if not manifest_path.exists():
        raise BundleError(f"{src_dir} 里没有 manifest.json（请先用 unpack 拆包）")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    layout = _layout_from_manifest(manifest)
    head = bytes.fromhex(manifest["head_hex"])
    blob_header = bytearray.fromhex(manifest["blob_header_hex"])
    blob_total_off = manifest.get("blob_total_off")
    entries_meta = manifest["entries"]
    notes: list[str] = []

    # 收集实际文件，计算新 offset
    plans: list[tuple[dict, Path, int]] = []
    offset = 0
    missing: list[str] = []
    for meta in entries_meta:
        name = meta["name"]
        path = safe_join(src_dir, name)
        if not path.exists():
            if allow_missing:
                missing.append(name)
                continue
            raise BundleError(f"缺少文件：{name}（用 --allow-missing 跳过）")
        size = path.stat().st_size
        plans.append((meta, path, offset))
        offset += size
    total = offset
    if missing:
        notes.append(f"跳过了 {len(missing)} 个缺失条目（它们会从目录里移除）")

    sizes = {p.relative_to(src_dir).as_posix() for p in src_dir.rglob("*") if p.is_file()}
    known = {m["name"] for m in entries_meta}
    extra = sorted(n for n in sizes if n not in known and n != "manifest.json")
    if extra and not allow_extra:
        notes.append(f"目录里有 {len(extra)} 个不在 manifest 中的文件，已忽略（例如 {extra[0]}）")

    directory = bytearray()
    for meta, path, off in plans:
        prefix = bytearray(bytes.fromhex(meta["prefix_hex"]))
        size = path.stat().st_size
        old_size = meta["size"]
        old_size2 = meta.get("size2")
        if layout.size2_off is not None:
            if old_size2 is None or old_size2 == old_size:
                new_size2 = size
            elif sync_size2:
                new_size2 = size
            else:
                new_size2 = old_size2
                if size != old_size:
                    notes.append(f"{meta['name']}: size 变了但 size2 保持 {old_size2}（压缩包请用 --sync-size2）")
        else:
            new_size2 = None
        ep = Entry(meta["name"], off, size, new_size2, bytes(prefix))
        directory += ep.patched(layout, off, size, new_size2) + meta["name"].encode("utf-8")

    dir_len = len(directory) + 4
    head_out = bytearray(head)
    struct.pack_into(">Q", head_out, manifest["dir_len_off"], dir_len)
    struct.pack_into(">I", head_out, manifest["count_off"], len(plans))

    # 基准样本是“截断包”：payload 被截短，blob 段总长也要跟着写实际值，否则解析不出来
    for blob_total_off in (manifest.get("blob_total_off"), 4):
        if blob_total_off is not None and 0 <= blob_total_off < len(blob_header):
            total_size = len(blob_header) - blob_total_off
            struct.pack_into(f">{'Q' if total_size == 8 else 'I'}", blob_header, blob_total_off, total)
            break
    else:
        notes.append("blob 总长度未更新（未能识别该字段）")

    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with tmp.open("wb") as dst:
        dst.write(head_out)
        dst.write(directory)
        dst.write(blob_header)
        for i, (meta, path, off) in enumerate(plans, 1):
            with path.open("rb") as fh:
                shutil.copyfileobj(fh, dst, 1 << 20)
            if progress and (i % 50 == 0 or i == len(plans)):
                print(f"  写入 {i}/{len(plans)}", file=sys.stderr)
    os.replace(tmp, out_path)
    return parse_bundle(out_path), notes


# ---------------------------------------------------------------- replace ----
def replace_entries(src: Path, out_path: Path, replacements: dict[str, Path],
                    progress: bool = True, layout: EntryLayout | None = None) -> tuple[Bundle, list[str]]:
    bundle = parse_bundle(src, layout)
    by_name = {e.name: e for e in bundle.entries}
    unknown = [n for n in replacements if n not in by_name]
    if unknown:
        raise BundleError("包里没有这些条目：" + ", ".join(unknown[:8]))

    sizes: list[int] = []
    for e in bundle.entries:
        if e.name in replacements:
            sizes.append(replacements[e.name].stat().st_size)
        else:
            sizes.append(e.size)
    offsets = []
    acc = 0
    for s in sizes:
        offsets.append(acc)
        acc += s
    total = acc

    layout = bundle.layout
    directory = bytearray()
    for e, off, size in zip(bundle.entries, offsets, sizes):
        size2 = e.size2
        if layout.size2_off is not None and e.size2 is not None and e.size2 == e.size:
            size2 = size
        directory += e.patched(layout, off, size, size2) + e.name.encode("utf-8")

    dir_len = len(directory) + 4
    head_out = bytearray(bundle.head)
    struct.pack_into(">Q", head_out, bundle.dir_len_off, dir_len)
    struct.pack_into(">I", head_out, bundle.count_off, bundle.count)

    blob_header = bytearray(bundle.blob_header)
    if bundle.blob_total is not None:
        total_size = len(blob_header) - bundle.blob_total_off_in_header
        struct.pack_into(f">{'Q' if total_size == 8 else 'I'}",
                         blob_header, bundle.blob_total_off_in_header, total)

    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    with src.open("rb") as fsrc, tmp.open("wb") as dst:
        dst.write(head_out)
        dst.write(directory)
        dst.write(blob_header)
        for i, (e, off, size) in enumerate(zip(bundle.entries, offsets, sizes), 1):
            repl = replacements.get(e.name)
            if repl is not None:
                with repl.open("rb") as fh:
                    shutil.copyfileobj(fh, dst, 1 << 20)
            else:
                fsrc.seek(bundle.base + e.offset)
                remaining = e.size
                while remaining:
                    chunk = fsrc.read(min(1 << 20, remaining))
                    if not chunk:
                        raise BundleError(f"{e.name} 数据被截断")
                    dst.write(chunk)
                    remaining -= len(chunk)
            if progress and (i % 50 == 0 or i == len(bundle.entries)):
                print(f"  复制 {i}/{len(bundle.entries)}", file=sys.stderr)
    os.replace(tmp, out_path)
    return parse_bundle(out_path), [f"替换 {len(replacements)} 个条目：{', '.join(replacements)}"]


# ----------------------------------------------------------------- verify ----
@dataclass
class VerifyReport:
    a: Bundle
    b: Bundle
    do_hash: bool
    same_names: bool
    only_a: list[str]
    only_b: list[str]
    changed: list[tuple[str, int, int]]   # (name, a_size, b_size)
    problems: int

    @property
    def ok(self) -> bool:
        return self.problems == 0

    def lines(self, limit: int = 40) -> list[str]:
        """和 CLI 输出完全一致的文本行。"""
        out: list[str] = []
        if not self.same_names:
            out.append("！条目列表不同")
            for n in self.only_a[:10]:
                out.append(f"   只在 A: {n}")
            for n in self.only_b[:10]:
                out.append(f"   只在 B: {n}")
        out.append(f"A: {self.a.path}  条目 {len(self.a.entries)}  "
                   f"payload {self.a.payload_total():,} 字节（{fmt_bytes(self.a.payload_total())}）")
        out.append(f"B: {self.b.path}  条目 {len(self.b.entries)}  "
                   f"payload {self.b.payload_total():,} 字节（{fmt_bytes(self.b.payload_total())}）")
        out.append(f"变化条目 {len(self.changed)}" + ("（含内容变化）" if self.do_hash else "（仅比较大小）"))
        for name, sa, sb in self.changed[:limit]:
            out.append(f"   {name:32s} {sa:,} -> {sb:,} 字节（{fmt_bytes(sa)} -> {fmt_bytes(sb)}）")
        if len(self.changed) > limit:
            out.append(f"   ... 还有 {len(self.changed) - limit} 个")
        return out


def sha256_stream(path: Path, offset: int, size: int) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        f.seek(offset)
        remaining = size
        while remaining:
            chunk = f.read(min(1 << 20, remaining))
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
    return h.hexdigest()


def compare(a: Bundle, b: Bundle, do_hash: bool = False) -> VerifyReport:
    names_a = [e.name for e in a.entries]
    names_b = [e.name for e in b.entries]
    same = names_a == names_b
    sa, sb = set(names_a), set(names_b)
    changed = []
    for ea, eb in zip(a.entries, b.entries):
        if ea.size != eb.size:
            changed.append((ea.name, ea.size, eb.size))
        elif do_hash:
            if sha256_stream(a.path, a.base + ea.offset, ea.size) != \
               sha256_stream(b.path, b.base + eb.offset, eb.size):
                changed.append((ea.name, ea.size, eb.size))
    return VerifyReport(a=a, b=b, do_hash=do_hash, same_names=same,
                        only_a=sorted(sa - sb), only_b=sorted(sb - sa),
                        changed=changed, problems=0 if same else 1)


def verify(a: Bundle, b: Bundle, do_hash: bool = False) -> int:
    rep = compare(a, b, do_hash)
    for line in rep.lines():
        print(line)
    return 0 if rep.ok else 1


# ----------------------------------------------------------------- core ------
# GUI 与 CLI 共用的“一个动作 = 一个函数”层。全部返回结构化结果，不打印任何东西；
# CLI 负责把结果排版成文本，GUI 负责把它渲染到控件里。

@dataclass
class CommandResult:
    ok: bool
    exit_code: int
    messages: list[str] = field(default_factory=list)   # 提示 / 警告 / 错误，纯文本
    data: dict = field(default_factory=dict)            # 结构化结果


@dataclass
class EntryRow:
    name: str
    offset: int
    size: int
    size2: int | None
    sha256: str | None = None


def bundle_rows(bundle: Bundle) -> list[EntryRow]:
    return [EntryRow(e.name, e.offset, e.size, e.size2) for e in bundle.entries]


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def info_text(b: Bundle) -> list[str]:
    """info 子命令的人类可读输出（除 JSON 分支以外的全部内容）。"""
    out = [
        f"文件      : {b.path}  ({b.file_size:,} 字节，{fmt_bytes(b.file_size)})",
        f"头部      : {b.head[:4]!r}  目录标记偏移 {b.dir_len_off - 4}",
        f"目录      : dir_len={b.dir_len}  count={b.count}  条目区 {len(b.directory):,} 字节（{fmt_bytes(len(b.directory))}）",
        f"条目布局  : {b.layout.label()}",
        f"blob 段   : {len(b.blob_header)} 字节, 记录总长={b.blob_total:,} 字节（{fmt_bytes(b.blob_total)}）",
        f"payload   : 起点 {b.base}, 合计 {b.payload_total():,} 字节（{fmt_bytes(b.payload_total())}），"
        f"文件尾剩余 {b.file_size - b.base - b.payload_total():,} 字节（{fmt_bytes(b.file_size - b.base - b.payload_total())}）",
    ]
    dups = sum(1 for e in b.entries if e.size2 == e.size)
    out.append(f"大小字段  : {dups}/{len(b.entries)} 个条目 size==size2")
    out.append("大小说明  : 大小=条目大小；size2=条目里存的第二份大小，正常包两者相同，压缩包可能不同")
    if b.entries:
        biggest = max(b.entries, key=lambda e: e.size)
        out.append(f"最大条目  : {biggest.name} ({biggest.size:,} 字节，{fmt_bytes(biggest.size)})")
        out.append("前 5 个   :")
        for e in b.entries[:5]:
            out.append(f"   {e.name:40s} off={e.offset:<12d} size={e.size:,} 字节（{fmt_bytes(e.size)}）")
    for w in b.warnings:
        out.append(f"警告      : {w}")
    return out


def info_json(b: Bundle) -> dict:
    return {
        "file": str(b.path), "size": b.file_size, "dir_len": b.dir_len, "count": b.count,
        "base": b.base, "blob_total": b.blob_total,
        "layout": b.layout.as_list(),
        "entries": [{"name": e.name, "offset": e.offset, "size": e.size, "size2": e.size2}
                    for e in b.entries],
        "warnings": b.warnings,
    }


def core_info(dat: str | Path, layout: str | None = None) -> CommandResult:
    b = parse_bundle(dat, _layout_or_none(layout))
    return CommandResult(True, 0, messages=[f"警告：{w}" for w in b.warnings],
                         data={"bundle": b, "info": info_json(b), "text": info_text(b)})


def core_unpack(dat: str | Path, out: str | Path, force: bool = False,
                layout: str | None = None, quiet: bool = False,
                stub: int = 0) -> CommandResult:
    """拆包。out 非空且未给 force 时直接返回失败（与 CLI 提示一致）。

    stub>0 时只把每个条目写成 stub 个字节（基准样本生成用，不会读真实 payload）。
    """
    b = parse_bundle(dat, _layout_or_none(layout))
    out = Path(out)
    if out.exists() and any(out.iterdir()) and not force:
        return CommandResult(False, 1, [f"{out} 非空，加 --force 覆盖"],
                             {"reason": "not_empty"})
    if out.exists() and force:
        shutil.rmtree(out)
    print(f"拆包 {b.path} -> {out}  （{b.count} 个条目）", file=sys.stderr)
    manifest = unpack(b, out, progress=not quiet, stub=stub)
    msgs = [f"警告：{w}" for w in manifest["warnings"]]
    return CommandResult(True, 0, msgs,
                         {"manifest": manifest, "out": out, "bundle": b,
                          "manifest_path": out / "manifest.json"})


def core_pack(src: str | Path, out: str | Path, *, force: bool = False, sync_size2: bool = False,
              allow_missing: bool = False, allow_extra: bool = False, check: str | Path | None = None,
              do_hash: bool = False, quiet: bool = False) -> CommandResult:
    src = Path(src)
    out = Path(out)
    if out.exists() and not force:
        return CommandResult(False, 1, [f"{out} 已存在，加 --force 覆盖"], {"reason": "exists"})
    bundle, notes = pack_dir(src, out, sync_size2=sync_size2,
                             allow_missing=allow_missing, allow_extra=allow_extra,
                             progress=not quiet)
    msgs = [f"提示：{n}" for n in notes]
    res = CommandResult(True, 0, msgs, {"bundle": bundle, "notes": notes, "out": out})
    if check is not None:
        rep = compare(parse_bundle(check), bundle, do_hash=do_hash)
        res.data["verify"] = rep
        res.data["verify_text"] = rep.lines()
        res.exit_code = 0 if rep.ok else 1
        res.ok = rep.ok
    return res


def read_replacements(specs: Iterable[str]) -> dict[str, Path]:
    """把 ``name=路径`` 列表解析成 {条目名: Path}，CLI 与 GUI 共用同一套校验。"""
    reps: dict[str, Path] = {}
    for spec in specs or []:
        if "=" not in spec:
            raise BundleError(f"--set 需要 name=路径 的形式：{spec!r}")
        name, _, path = spec.partition("=")
        p = Path(path)
        if not p.exists():
            raise BundleError(f"替换文件不存在：{p}")
        if not name.strip():
            raise BundleError(f"--set 条目名为空：{spec!r}")
        reps[name.strip()] = p
    if not reps:
        raise BundleError("至少要给一个 --set name=文件")
    return reps


def core_replace(dat: str | Path, out: str | Path, sets: Iterable[str], *, force: bool = False,
                 layout: str | None = None, check: str | Path | None = None,
                 do_hash: bool = False, quiet: bool = False) -> CommandResult:
    reps = read_replacements(sets)
    src = Path(dat)
    out = Path(out)
    if out.exists() and not force:
        return CommandResult(False, 1, [f"{out} 已存在，加 --force 覆盖"], {"reason": "exists"})
    bundle, notes = replace_entries(src, out, reps, progress=not quiet,
                                    layout=_layout_or_none(layout))
    msgs = [f"提示：{n}" for n in notes]
    res = CommandResult(True, 0, msgs, {"bundle": bundle, "notes": notes, "replacements": reps,
                                        "out": out, "dat": src})
    if check is not None:
        rep = compare(parse_bundle(check), bundle, do_hash=do_hash)
        res.data["verify"] = rep
        res.data["verify_text"] = rep.lines()
        res.exit_code = 0 if rep.ok else 1
        res.ok = rep.ok
    return res


def core_verify(a: str | Path, b: str | Path, do_hash: bool = False,
                layout: str | None = None) -> CommandResult:
    lay = _layout_or_none(layout)
    rep = compare(parse_bundle(a, lay), parse_bundle(b, lay), do_hash=do_hash)
    return CommandResult(rep.ok, 0 if rep.ok else 1, [], {"verify": rep, "verify_text": rep.lines()})


def core_dump_hex(dat: str | Path, length: int = 256) -> CommandResult:
    """返回十六进制 dump 的文本行（hex 视图与 GUI 共用）。"""
    path = Path(dat)
    with path.open("rb") as f:
        data = f.read(max(0, int(length)))
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hex_part = " ".join(f"{x:02x}" for x in chunk)
        text = "".join(chr(x) if 32 <= x < 127 else "." for x in chunk)
        lines.append(f"{i:08x}  {hex_part:<47}  {text}")
    return CommandResult(True, 0, [], {"lines": lines, "data": data, "size": path.stat().st_size})


# ----------------------------------------------------------------- updata ----
# 格式兼容性自检：拿仓库里的基准样本跑一遍解析，和随样本保存的 manifest 对比。
# 任何不一致都报告，FAIL 时退出码非 0，可直接当 CI 回归门禁。

DEFAULT_FIXTURE = Path("tests") / "fixtures" / "baseline"     # 相对程序所在目录
REMOTE_BASE = "https://editor.construct.net/r/"


def _fixture_path(explicit: str | Path | None) -> Path:
    if explicit:
        return Path(explicit)
    # 依次在：exe 所在目录、上级目录、当前工作目录、PyInstaller 解包目录里找
    bases: list[Path] = [app_dir(), app_dir().parent, Path.cwd()]
    mei = getattr(sys, "_MEIPASS", None)                      # noqa: SLF001
    if mei:
        bases.append(Path(mei))
    for base in bases:
        p = base / DEFAULT_FIXTURE
        if p.exists():
            return p
    return app_dir() / DEFAULT_FIXTURE


def probe_remote_version(timeout: float = 5.0, start: int | None = None,
                         known_min: int = 500, known_max: int = 530,
                         max_probe: int = 40) -> dict:
    """探测 editor.construct.net 上可用的最新 rNNN 版本号。

    做法：GET editor.construct.net 首页，从 ``<base href="r509-2/">`` 里取版本号
    （c3source 用的 ``/rNNN/main.js`` 现在对部分环境返回 403/404，首页最稳）；
    读不到首页时退回 HEAD 探测方式。
    """
    import re
    import urllib.error
    import urllib.request

    ua = {"User-Agent": f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) c3dat/{APP_VERSION}"}

    def ok(n: int) -> bool:
        req = urllib.request.Request(f"{REMOTE_BASE}{n}/main.js", method="HEAD", headers=ua)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return 200 <= r.status < 400
        except urllib.error.HTTPError as e:
            return 200 <= e.code < 400
        except Exception:                                    # noqa: BLE001
            return False

    # 1) 首页的 <base href="rNNN-x/">
    try:
        req = urllib.request.Request("https://editor.construct.net/", headers=ua)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            html = r.read(65536).decode("utf-8", "ignore")
        m = re.search(r'href=["\']r(\d{2,6})[-\w]*/?["\']', html)
        if m:
            return {"remote_ok": True, "latest": int(m.group(1)), "error": None, "via": "index"}
    except Exception:                                        # noqa: BLE001
        pass

    # 2) 退回 HEAD 探测
    hi = start or known_max
    for _ in range(max_probe):
        if ok(hi):
            break
        hi -= 5
    else:
        return {"remote_ok": False, "latest": None, "via": "head",
                "error": "探测失败（网络不可用或版本号范围不对）"}
    lo = max(known_min, hi - 20)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if ok(mid):
            lo = mid
        else:
            hi = mid - 1
    return {"remote_ok": ok(lo), "latest": lo if ok(lo) else None, "error": None, "via": "head"}


def updata_report(fixture: str | Path | None = None, remote: bool = False,
                  baseline_version: int | None = None) -> tuple[str, dict]:
    """返回 (level, detail)，level ∈ {OK, WARN, FAIL}。"""
    fx = _fixture_path(fixture)
    dat = fx / "assets.dat" if (fx / "assets.dat").exists() else fx / "assets.head.dat"
    mpath = fx / "manifest.json"
    detail: dict = {"fixture": str(fx), "dat": str(dat), "manifest": str(mpath),
                    "problems": [], "warnings": []}
    if not dat.exists():
        detail["problems"].append(f"找不到基准样本：{dat}")
        return "FAIL", detail
    if not mpath.exists():
        detail["problems"].append(f"找不到基准 manifest：{mpath}")
        return "FAIL", detail
    try:
        base_manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except Exception as e:                                   # noqa: BLE001
        detail["problems"].append(f"基准 manifest 无法解析：{e}")
        return "FAIL", detail

    try:
        b = parse_bundle(dat)
    except Exception as e:                                   # noqa: BLE001
        detail["problems"].append(f"基准样本解析失败：{type(e).__name__}: {e}")
        return "FAIL", detail

    detail["count"] = b.count
    detail["layout"] = b.layout.spec()
    detail["warnings"] = list(b.warnings)

    if b.layout.as_list()[:9] != (base_manifest.get("layout") or [])[:9]:
        detail["problems"].append(
            f"布局变了：现在 {b.layout.spec()}，基准 {','.join(map(str, base_manifest.get('layout') or []))}")
    if b.count != base_manifest.get("count"):
        detail["problems"].append(f"条目数变了：现在 {b.count}，基准 {base_manifest.get('count')}")

    base_entries = base_manifest.get("entries") or []
    cur = [(e.name, e.size) for e in b.entries]
    ref_names = [m.get("name") for m in base_entries]
    if cur != [(m.get("name"), m.get("size")) for m in base_entries] and cur != \
            [(m.get("name"), m.get("size")) for m in base_entries]:
        # 基准 manifest 允许只记录名字 / 大小，样本被截断时 payload 大小会不同，只比名字
        if [n for n, _ in cur] != ref_names:
            only_cur = [n for n, _ in cur if n not in set(ref_names)]
            only_ref = [n for n in ref_names if n not in {c for c, _ in cur}]
            if only_cur:
                detail["problems"].append(f"新增条目 {len(only_cur)} 个，例如 {only_cur[0]}")
            if only_ref:
                detail["problems"].append(f"丢失条目 {len(only_ref)} 个，例如 {only_ref[0]}")

    new_warn = [w for w in b.warnings if w not in (base_manifest.get("warnings") or [])]
    if new_warn:
        detail["warnings_new"] = new_warn
        detail["problems"].append("出现了新的 warning：" + "; ".join(new_warn))

    if remote:
        try:
            r = probe_remote_version()
            detail["remote"] = r
            if not r.get("remote_ok"):
                detail["warnings"].append(f"远端探测失败：{r.get('error')}")
            elif baseline_version is not None and r.get("latest") is not None \
                    and r["latest"] > baseline_version:
                detail["warnings"].append(
                    f"远端已有更新的版本 r{r['latest']}（基准 r{baseline_version}），"
                    f"建议用新版本导出的包再跑一次 make-fixture")
        except Exception as e:                               # noqa: BLE001
            detail["warnings"].append(f"远端探测异常：{e}")

    if detail["problems"]:
        return "FAIL", detail
    if detail["warnings"]:
        return "WARN", detail
    return "OK", detail


def core_updata(fixture: str | Path | None = None, remote: bool = False,
                baseline_version: int | None = None) -> CommandResult:
    level, detail = updata_report(fixture, remote, baseline_version)
    lines = [f"基准样本 : {detail['fixture']}"]
    if level == "FAIL" and "count" not in detail:
        for p in detail["problems"]:
            lines.append(f"FAIL    : {p}")
        return CommandResult(False, 1, lines, {"level": level, "detail": detail})
    base_count = None
    try:
        base_count = json.loads(Path(detail["manifest"]).read_text(encoding="utf-8")).get("count")
    except Exception:                                        # noqa: BLE001
        pass
    lines.append(f"条目数   : {detail.get('count')}（基准 {base_count}）")
    lines.append(f"条目布局 : {detail.get('layout')}")
    for w in detail.get("warnings", []):
        lines.append(f"warning  : {w}")
    for p in detail.get("problems", []):
        lines.append(f"FAIL    : {p}")
    r = detail.get("remote")
    if r is not None:
        if r.get("remote_ok"):
            lines.append(f"远端最新 : r{r.get('latest')}")
        else:
            lines.append(f"远端     : 探测失败（{r.get('error')}）")
    lines.append(f"结论     : {level}")
    return CommandResult(level != "FAIL", 0 if level != "FAIL" else 1,
                         detail.get("problems", []) + detail.get("warnings", []),
                         {"level": level, "detail": detail, "text": lines})


def make_fixture(dat: str | Path, fixture_dir: str | Path, stub: int = STUB_BYTES) -> dict:
    """从真实包生成基准样本（头/目录完整、payload 截短），可选顺带探测远端最新版本。

    返回 {"manifest": ..., "dat": 样本路径, "remote": 远端信息或 None}。
    """
    src = Path(dat)
    fx = Path(fixture_dir)
    b = parse_bundle(src)
    stub_dir = fx / "stub"
    if stub_dir.exists():
        shutil.rmtree(stub_dir)
    manifest = unpack(b, stub_dir, progress=False, stub=stub)
    real_manifest = build_manifest(b, source=str(src))
    real_manifest["fixture_note"] = (f"基准样本：头/目录区与 {src.name} 完全一致，"
                                     f"payload 每个条目截成 {stub} 字节（共 {b.count} 个条目）")
    (stub_dir / "manifest.json").write_text(
        json.dumps(real_manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    sample = fx / "assets.dat"
    pack_dir(stub_dir, sample, allow_missing=True, allow_extra=True, progress=False)
    # 打包后 entry 大小变成截短后的值，真正要写进 manifest 的是样本自身的结构
    sample_manifest = build_manifest(parse_bundle(sample), source=str(src))
    sample_manifest["fixture_note"] = real_manifest["fixture_note"]
    (fx / "manifest.json").write_text(
        json.dumps(sample_manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(stub_dir)
    remote = None
    try:
        remote = probe_remote_version()
    except Exception as e:                                   # noqa: BLE001
        remote = {"remote_ok": False, "error": str(e)}
    return {"manifest": sample_manifest, "dat": sample, "remote": remote}


# ------------------------------------------------------------------- cli -----
def cmd_info(args) -> int:
    res = core_info(args.dat, args.layout)
    b: Bundle = res.data["bundle"]
    if args.json:
        print(json.dumps(res.data["info"], ensure_ascii=False, indent=1))
        return 0
    for line in res.data["text"]:
        print(line)
    return 0


def cmd_unpack(args) -> int:
    try:
        res = core_unpack(args.dat, args.out, force=args.force, layout=args.layout,
                          quiet=args.quiet)
    except BundleError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    if not res.ok:
        print(f"错误：{res.messages[0]}", file=sys.stderr)
        return 2
    print(f"完成：{res.data['manifest_path']}")
    for m in res.messages:
        print(m)
    return 0


def cmd_pack(args) -> int:
    res = core_pack(args.dir, args.out, force=args.force, sync_size2=args.sync_size2,
                    allow_missing=args.allow_missing, allow_extra=args.allow_extra,
                    check=args.check, do_hash=args.hash, quiet=args.quiet)
    if not res.ok and "bundle" not in res.data:
        print(f"错误：{res.messages[0]}", file=sys.stderr)
        return 2
    bundle: Bundle = res.data["bundle"]
    print(f"完成：{args.out}  ({bundle.file_size:,} 字节，{fmt_bytes(bundle.file_size)}, "
          f"{bundle.count} 个条目, payload {bundle.payload_total():,} 字节，{fmt_bytes(bundle.payload_total())})")
    for m in res.messages:
        print(m)
    if "verify_text" in res.data:
        for line in res.data["verify_text"]:
            print(line)
        return res.exit_code
    return 0


def cmd_replace(args) -> int:
    res = core_replace(args.dat, args.out, args.set or [], force=args.force, layout=args.layout,
                       check=args.check, do_hash=args.hash, quiet=args.quiet)
    if not res.ok and "bundle" not in res.data:
        print(f"错误：{res.messages[0]}", file=sys.stderr)
        return 2
    bundle: Bundle = res.data["bundle"]
    print(f"完成：{args.out}  ({bundle.file_size:,} 字节，{fmt_bytes(bundle.file_size)})")
    for m in res.messages:
        print(m)
    if "verify_text" in res.data:
        for line in res.data["verify_text"]:
            print(line)
        return res.exit_code
    return 0


def cmd_verify(args) -> int:
    res = core_verify(args.a, args.b, do_hash=args.hash, layout=args.layout)
    for line in res.data["verify_text"]:
        print(line)
    return res.exit_code


def cmd_dump_hex(args) -> int:
    res = core_dump_hex(args.dat, args.length)
    for line in res.data["lines"]:
        print(line)
    return 0


def cmd_updata(args) -> int:
    res = core_updata(args.fixture, remote=args.remote, baseline_version=args.baseline_version)
    for line in res.data.get("text") or res.messages:
        print(line)
    return res.exit_code


def cmd_make_fixture(args) -> int:
    info = make_fixture(args.dat, args.fixture, stub=args.stub)
    m = info["manifest"]
    print(f"已生成基准样本：{info['dat']}")
    print(f"  manifest    : {Path(args.fixture) / 'manifest.json'}")
    print(f"  条目数      : {m['count']}")
    print(f"  条目布局    : {','.join(str(x) for x in m['layout'])}")
    print(f"  样本大小    : {info['dat'].stat().st_size} 字节（payload 每项 {args.stub} 字节）")
    r = info.get("remote")
    if r and r.get("remote_ok"):
        print(f"  远端最新    : r{r.get('latest')}")
    print("下一步：python c3dat.py updata" + (f" --baseline-version {r['latest']}" if r and r.get("latest") else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="c3dat.py",
        description="通用 Construct 3 资源包（assets.dat）拆包 / 打包工具；"
                    "不带子命令运行会打开图形界面",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    p.add_argument("--gui", action="store_true", help="打开图形界面（等同不带子命令运行）")
    sub = p.add_subparsers(dest="cmd")

    pi = sub.add_parser("info", help="查看包结构并自动识别布局")
    pi.add_argument("dat")
    pi.add_argument("--json", action="store_true", help="只输出 JSON")
    pi.add_argument("--layout", metavar="SPEC",
                    help="强制指定条目布局：prefix,nameLenOff,nameLenSize,off,offSize,size,sizeSize[,size2,size2Size]")
    pi.set_defaults(func=cmd_info)

    pu = sub.add_parser("unpack", help="拆包到目录（生成 manifest.json）")
    pu.add_argument("dat")
    pu.add_argument("-o", "--out", required=True)
    pu.add_argument("--force", action="store_true")
    pu.add_argument("--layout", metavar="SPEC", help="强制指定条目布局（同 info --layout）")
    pu.add_argument("-q", "--quiet", action="store_true")
    pu.set_defaults(func=cmd_unpack)

    pp = sub.add_parser("pack", help="从拆包目录重新打包")
    pp.add_argument("dir")
    pp.add_argument("-o", "--out", required=True)
    pp.add_argument("--force", action="store_true")
    pp.add_argument("--sync-size2", action="store_true",
                    help="size2 与 size 不同时也强制同步（默认保留 size2）")
    pp.add_argument("--allow-missing", action="store_true", help="允许缺失文件（默认报错）")
    pp.add_argument("--allow-extra", action="store_true", help="允许目录里有多余文件（默认忽略并提示）")
    pp.add_argument("--check", metavar="ORIG", help="打包后和原始包对比")
    pp.add_argument("--hash", action="store_true", help="对比时逐条目算哈希")
    pp.add_argument("-q", "--quiet", action="store_true")
    pp.set_defaults(func=cmd_pack)

    pr = sub.add_parser("replace", help="只替换部分条目，其余原样流式拷贝")
    pr.add_argument("dat")
    pr.add_argument("-o", "--out", required=True)
    pr.add_argument("--set", action="append", metavar="NAME=FILE",
                    help="替换条目，可重复：--set index.html=new.html")
    pr.add_argument("--force", action="store_true")
    pr.add_argument("--layout", metavar="SPEC", help="强制指定条目布局（同 info --layout）")
    pr.add_argument("--check", metavar="ORIG", help="完成后和原始包对比")
    pr.add_argument("--hash", action="store_true")
    pr.add_argument("-q", "--quiet", action="store_true")
    pr.set_defaults(func=cmd_replace)

    pv = sub.add_parser("verify", help="对比两个包")
    pv.add_argument("a")
    pv.add_argument("b")
    pv.add_argument("--hash", action="store_true", help="逐条目比较 sha256（慢但可靠）")
    pv.add_argument("--layout", metavar="SPEC", help="强制指定条目布局（同 info --layout）")
    pv.set_defaults(func=cmd_verify)

    ph = sub.add_parser("dump-hex", help="打印文件头部十六进制（排查未知格式）")
    ph.add_argument("dat")
    ph.add_argument("-n", "--length", type=int, default=256)
    ph.set_defaults(func=cmd_dump_hex)

    pa = sub.add_parser("updata", help="格式兼容性自检（基准样本回归，FAIL 时退出码非 0）")
    pa.add_argument("--fixture", metavar="DIR", help="基准样本目录（默认 tests/fixtures/baseline）")
    pa.add_argument("--remote", action="store_true", help="顺带探测 editor.construct.net 最新版本")
    pa.add_argument("--baseline-version", type=int, default=None, help="基准对应的版本号，如 506")
    pa.set_defaults(func=cmd_updata)

    pf = sub.add_parser("make-fixture",
                        help="用真实包重新生成基准样本（头/目录完整、payload 截短），用于格式变化回归")
    pf.add_argument("dat")
    pf.add_argument("--fixture", metavar="DIR", default=str(_fixture_path(None)),
                    help="输出目录（默认程序目录下的 tests/fixtures/baseline）")
    pf.add_argument("--stub", type=int, default=STUB_BYTES,
                    help=f"payload 每项保留的字节数（默认 {STUB_BYTES}）")
    pf.set_defaults(func=cmd_make_fixture)
    return p


def _run_gui(extra: list[str] | None = None) -> int:
    """在包导入层面就避开 CLI 冲突地启动 GUI。"""
    try:
        from c3dat_gui import main as gui_main
    except ImportError as e:                                  # pragma: no cover
        print(f"无法启动图形界面：缺少 PySide6（{e}）\n"
              f"请先安装：pip install PySide6\n"
              f"命令行用法：python c3dat.py --help", file=sys.stderr)
        return 3
    return gui_main(extra or [])


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] == "--gui" or (argv and argv[0] == "gui"):
        rest = argv[1:] if argv and argv[0] in ("--gui", "gui") else []
        return _run_gui(rest)
    # 打包后的 --windowed exe 没有控制台：带子命令运行时接回父控制台
    attach_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "func", None) is None:
        return _run_gui()
    try:
        code = args.func(args)
    except BundleError as e:
        print(f"错误：{e}", file=sys.stderr)
        code = 2
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except Exception:                                    # noqa: BLE001
            pass
    return code


if __name__ == "__main__":
    raise SystemExit(main())
