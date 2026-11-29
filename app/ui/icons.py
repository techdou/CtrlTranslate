"""内嵌 SVG 图标系统：Lucide 线框图标与产品专用符号，按主题色着色渲染。

图标以 SVG 源码内嵌为字符串——不引外部资源文件，避开 PyInstaller 打包
后的资源路径坑。QSvgRenderer 不支持 currentColor 关键字，body 里的
currentColor 占位在渲染前做字符串替换，这是最稳的着色方式。

渲染结果按 (图标名, 颜色, 尺寸) 缓存；2x 物理像素渲染 + devicePixelRatio
保证高分屏（125%/150% 缩放）下图标边缘不糊。
"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# Lucide 1.83.0 (https://github.com/lucide-icons/lucide/tree/1.83.0/icons).
# Shared SVG attributes are set in get_icon(). See assets/lucide-LICENSE.txt.
_ICONS: dict[str, str] = {
    'volume-2': (
        '<path d="M11 4.702a.705.705 0 0 0-1.203-.498L6.413 7.587A1.4 1.4 0 0 1 5.416 8H3a1 1 0 0 0-1 1'
        'v6a1 1 0 0 0 1 1h2.416a1.4 1.4 0 0 1 .997.413l3.383 3.384A.705.705 0 0 0 11 19.298z"/>'
        '<path d="M16 9a5 5 0 0 1 0 6"/>'
        '<path d="M19.364 18.364a9 9 0 0 0 0-12.728"/>'
    ),
    'star': (
        '<path d="M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.5'
        '3.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-'
        '4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 '
        '0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z"/>'
    ),
    'copy': (
        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/>'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'
    ),
    'rotate-cw': (
        '<path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/>'
        '<path d="M21 3v5h-5"/>'
    ),
    'pin': (
        '<path d="M12 17v5"/>'
        '<path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 '
        '1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0'
        ' 0 0 0 4 1 1 0 0 1 1 1z"/>'
    ),
    'chevron-down': '<path d="m6 9 6 6 6-6"/>',
    'chevron-up': '<path d="m18 15-6-6-6 6"/>',
    'languages': (
        '<path d="m5 8 6 6"/>'
        '<path d="m4 14 6-6 2-3"/>'
        '<path d="M2 5h12"/>'
        '<path d="M7 2h1"/>'
        '<path d="m22 22-5-10-5 10"/>'
        '<path d="M14 18h6"/>'
    ),
    'mouse-pointer-click': (
        '<path d="M14 4.1 12 6"/>'
        '<path d="m5.1 8-2.9-.8"/>'
        '<path d="m6 12-1.9 2"/>'
        '<path d="M7.2 2.2 8 5.1"/>'
        '<path d="M9.037 9.69a.498.498 0 0 1 .653-.653l11 4.5a.5.5 0 0 1-.074.949l-4.349 1.041a1 1 0 0 '
        '0-.74.739l-1.04 4.35a.5.5 0 0 1-.95.074z"/>'
    ),
    'palette': (
        '<path d="M12 22a1 1 0 0 1 0-20 10 9 0 0 1 10 9 5 5 0 0 1-5 5h-2.25a1.75 1.75 0 0 0-1.4 2.8l.3.'
        '4a1.75 1.75 0 0 1-1.4 2.8z"/>'
        '<circle cx="13.5" cy="6.5" r=".5" fill="currentColor"/>'
        '<circle cx="17.5" cy="10.5" r=".5" fill="currentColor"/>'
        '<circle cx="6.5" cy="12.5" r=".5" fill="currentColor"/>'
        '<circle cx="8.5" cy="7.5" r=".5" fill="currentColor"/>'
    ),
    'database': (
        '<ellipse cx="12" cy="5" rx="9" ry="3"/>'
        '<path d="M3 5V19A9 3 0 0 0 21 19V5"/>'
        '<path d="M3 12A9 3 0 0 0 21 12"/>'
    ),
    'cloud-upload': (
        '<path d="M12 13v8"/>'
        '<path d="M5 16.75A7 7 0 1115.71 9h1.79a4.5 4.5 0 011.5 8.742"/>'
        '<path d="m9 16 3-3 3 3"/>'
    ),
    'search': '<path d="m21 21-4.34-4.34"/><circle cx="11" cy="11" r="8"/>',
    'book-open': (
        '<path d="M12 5v16"/>'
        '<path d="M20.001 19A2 2 0 0022 17V5a2 2 0 00-1.999-2L16 3.002A5 5 0 0012 5a5 5 0 00-4-2H4a2 2 '
        '0 00-2 2v12a2 2 0 001.999 2H8a5 5 0 014 2 5 5 0 014-2z"/>'
    ),
    'rotate-ccw-clock': (
        '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>'
        '<path d="M3 3v5h5"/>'
        '<path d="M12 7v5l4 2"/>'
    ),
    'x': '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    'settings-2': (
        '<path d="M14 17H5"/>'
        '<path d="M19 7h-9"/>'
        '<circle cx="17" cy="17" r="3"/>'
        '<circle cx="7" cy="7" r="3"/>'
    ),
    'book-open-text': (
        '<path d="M12 5v16"/>'
        '<path d="M16 13h2"/>'
        '<path d="M16 9h2"/>'
        '<path d="M20.001 19A2 2 0 0022 17V5a2 2 0 00-1.999-2L16 3.002A5 5 0 0012 5a5 5 0 00-4-2H4a2 2 '
        '0 00-2 2v12a2 2 0 001.999 2H8a5 5 0 014 2 5 5 0 014-2z"/>'
        '<path d="M6 13h2"/>'
        '<path d="M6 9h2"/>'
    ),

    # CtrlTranslate symbols and selected states.
    "selection-translate": (
        '<path d="M4 8V5a1 1 0 0 1 1-1h3m8 0h3a1 1 0 0 1 1 1v3m0 8v3a1 1 0 0 1-1 1h-3'
        ' M8 20H5a1 1 0 0 1-1-1v-3"/><path d="M8 10h8m-8 4h5"/>'
    ),
    "stop": '<rect x="7" y="7" width="10" height="10" rx="1.5" fill="currentColor" stroke="none"/>',
}
for _name in ("pin", "star"):
    _ICONS[f"{_name}-filled"] = f'<g fill="currentColor">{_ICONS[_name]}</g>'


_cache: dict[tuple[str, str, int], QIcon] = {}


def get_icon(name: str, color: str | QColor, size: int = 16) -> QIcon:
    """取着色后的图标。color 接受 '#RRGGBB' 或 QColor；size 为逻辑像素边长。"""
    qcolor = QColor(color) if isinstance(color, str) else color
    key = (name, qcolor.name(), size)
    hit = _cache.get(key)
    if hit is not None:
        return hit
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round">{_ICONS[name]}</svg>'
    ).replace("currentColor", qcolor.name())
    dpr = 2  # 超采样渲染，交给 devicePixelRatio 缩回逻辑尺寸
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter, QRectF(0, 0, size * dpr, size * dpr))
    painter.end()
    pm.setDevicePixelRatio(dpr)
    result = QIcon(pm)
    _cache[key] = result
    return result


def available() -> tuple[str, ...]:
    return tuple(_ICONS)
