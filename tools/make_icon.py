#!/usr/bin/env python3
"""生成 c3dat 的应用图标（PNG + ICO）。

设计：圆角方形渐变背景（靛蓝 → 紫）+ 白色立体打包箱，箱身一条琥珀色胶带，
整体简洁专业，契合“Construct 3 资源包拆包 / 打包”的主题。

用法：python tools/make_icon.py
输出：icon/c3dat.png、icon/c3dat.ico
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ICON_DIR = ROOT / "icon"

S = 512          # 设计尺寸（超采样，再缩小抗锯齿）
SS = 4           # 超采样倍数
SIZE = S * SS


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def gradient(size: int) -> Image.Image:
    """竖直渐变背景：#4F46E5 靛蓝 -> #7C3AED 紫。"""
    top = (79, 70, 229)     # 4F46E5
    bot = (124, 58, 237)    # 7C3AED
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = img.load()
    for y in range(size):
        t = y / (size - 1)
        r = int(lerp(top[0], bot[0], t))
        g = int(lerp(top[1], bot[1], t))
        b = int(lerp(top[2], bot[2], t))
        for x in range(size):
            px[x, y] = (r, g, b, 255)
    return img


def rounded_mask(size: int, radius: float) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


def box(d: ImageDraw.ImageDraw, cx: float, cy: float, w: float, h: float,
        depth: float, color_front, color_top, color_side):
    """画一个等轴测（isometric）立体箱子。"""
    x0, y0 = cx - w / 2, cy - h / 2
    x1, y1 = cx + w / 2, cy + h / 2
    dx, dy = depth, depth

    # 侧面（先画，作为阴影底）
    d.polygon([(x1, y0), (x1 + dx, y0 - dy), (x1 + dx, y1 - dy), (x1, y1)],
              fill=color_side)
    # 顶面
    d.polygon([(x0, y0), (x1, y0), (x1 + dx, y0 - dy), (x0 + dx, y0 - dy)],
              fill=color_top)
    # 正面
    d.rounded_rectangle([x0, y0, x1, y1], radius=min(w, h) * 0.14, fill=color_front)
    # 正面的描边，增加质感
    d.rounded_rectangle([x0, y0, x1, y1], radius=min(w, h) * 0.14,
                        outline=(255, 255, 255, 120), width=max(2, int(SIZE * 0.004)))


def tape(d: ImageDraw.ImageDraw, cx: float, cy: float, w: float, h: float,
         depth: float, color):
    """箱身一条横向胶带（覆盖正面与两侧面，带折角）。"""
    x0, x1 = cx - w / 2, cx + w / 2
    ty0, ty1 = cy - h * 0.11, cy + h * 0.11
    dx, dy = depth, depth
    d.polygon([(x0, ty0), (x1, ty0), (x1 + dx, ty0 - dy), (x0 + dx, ty0 - dy)],
              fill=color)
    d.polygon([(x1, ty0), (x1 + dx, ty0 - dy), (x1 + dx, ty1 - dy), (x1, ty1)],
              fill=color)
    d.rounded_rectangle([x0, ty0, x1, ty1], radius=h * 0.11, fill=color)
    # 胶带折角的高光
    d.rectangle([x0 + w * 0.06, ty0 + h * 0.1, x1 - w * 0.06, ty0 + h * 0.24],
                fill=(255, 255, 255, 90))


def draw() -> Image.Image:
    size = SIZE
    img = gradient(size)

    # 圆角裁切
    radius = size * 0.22
    img.putalpha(rounded_mask(size, radius))
    d = ImageDraw.Draw(img, "RGBA")

    # 背景顶部高光，增加立体感
    gloss = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gloss)
    gd.ellipse([size * 0.1, -size * 0.2, size * 0.9, size * 0.5], fill=(255, 255, 255, 36))
    gloss = gloss.filter(ImageFilter.GaussianBlur(size * 0.05))
    img = Image.alpha_composite(img, gloss)
    d = ImageDraw.Draw(img, "RGBA")

    # 箱子：居中、占大部分空间
    cx, cy = size / 2, size * 0.54
    bw, bh = size * 0.46, size * 0.36
    depth = size * 0.10

    box(d, cx, cy, bw, bh, depth,
        color_front=(255, 255, 255, 255),
        color_top=(243, 244, 246, 255),
        color_side=(217, 219, 223, 255))

    # 胶带：琥珀色 #F59E0B，略微偏上
    tape(d, cx + depth * 0.5, cy - bh * 0.02, bw - depth, bh * 0.22, depth,
         color=(245, 158, 11, 255))

    # 箱盖缝线（正面上下细线，强化“打包箱”感）
    d.line([cx - bw * 0.32, cy - bh * 0.36, cx + bw * 0.32, cy - bh * 0.36],
           fill=(156, 163, 175, 200), width=max(2, int(SIZE * 0.0035)))
    d.line([cx - bw * 0.32, cy + bh * 0.36, cx + bw * 0.32, cy + bh * 0.36],
           fill=(156, 163, 175, 200), width=max(2, int(SIZE * 0.0035)))

    return img


def main() -> None:
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    big = draw().resize((S, S), Image.LANCZOS)
    big.save(ICON_DIR / "c3dat.png", "PNG")

    sizes = [16, 24, 32, 48, 64, 128, 256, 512]
    # Pillow 的多尺寸 ICO：append_images 顺序要与 sizes 对应，且按尺寸降序更稳妥
    resized = [big.resize((s, s), Image.LANCZOS) for s in sorted(sizes, reverse=True)]
    resized[0].save(ICON_DIR / "c3dat.ico", format="ICO",
                    sizes=[(s, s) for s in sorted(sizes, reverse=True)],
                    append_images=resized[1:])
    print(f"已生成 {ICON_DIR / 'c3dat.png'} 和 {ICON_DIR / 'c3dat.ico'}")


if __name__ == "__main__":
    main()
