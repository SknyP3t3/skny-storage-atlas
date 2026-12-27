# app.py
# SKNY Storage Atlas - Windows Storage Visualizer
#
# Sections
#   1. Imports, paths and crash log
#   2. Theme palette
#   3. Background workers (telemetry, system layers, directory scan)
#   4. Partition bar widget
#   5. System layer cards
#   6. Treemap widget (squarified, hover, click-to-drill)
#   7. MainWindow
#   8. Application entry point

# --- 1. Imports, paths and crash log ---------------------------------------
import gc
import os
import sys
import time
import threading
import traceback
import subprocess
import json

from PySide6.QtCore import Qt, QThread, Signal, QRectF, QPointF, QTimer, QSize
from PySide6.QtGui import (QColor, QFont, QPainter, QPen, QBrush, QFontMetrics, QLinearGradient, QRadialGradient,
                           QPainterPath, QIcon, QPixmap)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
    QComboBox, QProgressBar, QFrame, QSplitter, QTreeWidget, QTreeWidgetItem, QHeaderView,
    QScrollArea, QSizePolicy, QToolTip,
)

BASE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QTabWidget, QTableWidget, QTableWidgetItem, QMenu, QFileDialog, QLineEdit,
    QStyledItemDelegate, QStyle, QAbstractItemView,
)
import atlas_features
from system_layers import (  # noqa: E402
    get_volume_info, get_disk_info, get_system_layers, scan_directory_tree,
    squarify, format_bytes, ScanNode,
)

APP_TITLE = "SKNY LABS Storage Atlas - Windows Storage Visualizer"


def _log_crash(exc_type, exc, tb):
    try:
        with open(os.path.join(BASE_DIR, "storage_atlas_error.log"), "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
            traceback.print_exception(exc_type, exc, tb, file=fh)
    except Exception:
        pass
    sys.__excepthook__(exc_type, exc, tb)


sys.excepthook = _log_crash

# --- 2. Theme palette ---------------------------------------------------------
BG = "#0F1117"
PANEL = "#161B22"
PANEL_ALT = "#1B2130"
BORDER = "#2A3140"
TEXT = "#E6EAF2"
MUTED = "#8B95A8"
ACCENT = "#4C8DFF"

CATEGORY_COLORS = {
    "Boot & EFI": "#D9A12B",        # burnished gold
    "Kernel & Drivers": "#C8323C",  # crimson metallic
    "WinSxS": "#6E56C8",            # cobalt chrome violet
    "Virtual Memory": "#C75A8E",    # anodized rose chrome
    "Programs & Apps": "#3B78D8",   # brushed titanium blue
    "User Data": "#1FA37A",         # emerald alloy
    "Cache & Temp": "#D2762E",      # anodized copper
    "Other": "#6B778C",             # gunmetal
    "Free Space": "#4A5568",        # gunmetal slate
}

PARTITION_COLORS = {
    "EFI System": "#D9A12B",
    "Microsoft Reserved": "#8C97A8",
    "Recovery": "#D2762E",
    "Unallocated": "#2A3140",
}

STYLESHEET = f"""
QMainWindow, QWidget {{ background: {BG}; color: {TEXT}; font-family: 'Segoe UI'; font-size: 12px; }}
QFrame#Panel {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#TopBar {{ background: {PANEL}; border-bottom: 1px solid {BORDER}; }}
QLabel#Title {{ font-size: 18px; font-weight: 700; color: #FFFFFF; letter-spacing: 0.5px; }}
QLabel#Subtitle {{ color: {MUTED}; font-size: 11px; }}
QLabel#PanelTitle {{ font-size: 13px; font-weight: 600; color: #FFFFFF; background: transparent; }}
QLabel#Muted {{ color: {MUTED}; background: transparent; }}
QLabel#Crumb {{ color: {TEXT}; background: transparent; font-size: 12px; }}
QComboBox {{ background: {PANEL_ALT}; border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 10px; min-width: 330px; color: {TEXT}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {PANEL_ALT}; color: {TEXT}; selection-background-color: #2B3A55; border: 1px solid {BORDER}; }}
QPushButton {{ background: #22304A; border: 1px solid #31456B; border-radius: 6px; padding: 6px 14px; color: #FFFFFF; font-weight: 600; }}
QPushButton:hover {{ background: #2B3D5E; }}
QPushButton:disabled {{ color: #5C667A; background: #1A2030; border-color: {BORDER}; }}
QPushButton#Primary {{ background: {ACCENT}; border-color: {ACCENT}; }}
QPushButton#Primary:hover {{ background: #629BFF; }}
QProgressBar {{ background: {PANEL_ALT}; border: 1px solid {BORDER}; border-radius: 5px; height: 10px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QTreeWidget {{ background: {PANEL}; border: none; color: {TEXT}; alternate-background-color: #131822; outline: none; }}
QTreeWidget::item {{ padding: 3px 2px; }}
QTreeWidget::item:selected {{ background: #243352; }}
QHeaderView::section {{ background: {PANEL_ALT}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER}; padding: 4px 6px; font-weight: 600; }}
QScrollArea {{ border: none; background: {PANEL}; }}
QScrollBar:vertical {{ background: {PANEL}; width: 10px; }}
QScrollBar::handle:vertical {{ background: #303A4D; border-radius: 5px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QSplitter::handle {{ background: {BG}; }}
QToolTip {{ background: #1B2130; color: {TEXT}; border: 1px solid #3A455C; padding: 6px; }}
"""


TAB_STYLE = """
QTabWidget::pane { border: none; background: #0F1117; }
QTabBar::tab { background: #161B22; color: #AAB4C6; padding: 8px 20px; border: 1px solid #2A3140; border-bottom: none; margin-right: 2px; font-weight: 600; }
QTabBar::tab:selected { background: #22304A; color: #FFFFFF; border-top: 2px solid #8FBBFF; }
QTabBar::tab:hover { color: #FFFFFF; }
QTableWidget { background: #161B22; alternate-background-color: #131822; color: #E6EAF2; gridline-color: #232A38; border: none; }
QHeaderView::section { background: #1B2130; color: #8B95A8; border: none; border-bottom: 1px solid #2A3140; padding: 4px 6px; font-weight: 600; }
QLineEdit { background: #1B2130; border: 1px solid #2A3140; border-radius: 6px; padding: 5px 8px; color: #E6EAF2; }
QMenu { background: #1B2130; color: #E6EAF2; border: 1px solid #3A455C; }
QMenu::item:selected { background: #2B3A55; }
"""


def shade(hex_color: str, factor: float) -> QColor:
    c = QColor(hex_color)
    return QColor(min(255, int(c.red() * factor)), min(255, int(c.green() * factor)),
                  min(255, int(c.blue() * factor)))


# --- 3. Background workers ----------------------------------------------------

def _mix(c: QColor, other: QColor, t: float) -> QColor:
    return QColor(
        int(c.red() + (other.red() - c.red()) * t),
        int(c.green() + (other.green() - c.green()) * t),
        int(c.blue() + (other.blue() - c.blue()) * t),
    )


def paint_metallic_tile(p: QPainter, rect: QRectF, base_hex: str, depth: int = 0,
                        container: bool = False, free: bool = False, radius: float = 0.0) -> None:
    """Paint one machined metallic tile with directional cushion shading.

    Bright specular sheen toward the top-left, saturated metallic mid-tone,
    deep shadow toward the lower-right, bright inner top/left bevel and a dark
    recessed outer edge.
    """
    if rect.width() < 1 or rect.height() < 1:
        return
    base = QColor(base_hex)
    if free:
        base = QColor("#4A5568")
    # Depth variation: nested tiles are slightly brighter and more saturated.
    if depth >= 1:
        base = _mix(base, QColor("#FFFFFF"), 0.06)
    if container:
        base = _mix(base, QColor("#000000"), 0.28)

    white = QColor("#FFFFFF")
    black = QColor("#000000")
    spec = _mix(base, white, 0.42 if not free else 0.34)
    sheen = _mix(base, white, 0.16)
    mid = base
    low = _mix(base, black, 0.38)
    deep = _mix(base, black, 0.68)

    grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    grad.setColorAt(0.00, spec)
    grad.setColorAt(0.05, sheen)
    grad.setColorAt(0.16, mid)
    grad.setColorAt(0.62, _mix(mid, low, 0.35))
    grad.setColorAt(0.80, low)
    grad.setColorAt(1.00, deep)

    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(grad))
    if radius > 0:
        p.drawRoundedRect(rect, radius, radius)
    else:
        p.drawRect(rect)

    # Soft radial cushion highlight near the top-left.
    if rect.width() > 6 and rect.height() > 6:
        cx = rect.left() + rect.width() * 0.22
        cy = rect.top() + rect.height() * 0.18
        rad = max(rect.width(), rect.height()) * 0.42
        rg = QRadialGradient(QPointF(cx, cy), rad)
        hi = QColor(255, 255, 255, 70 if not free else 45)
        rg.setColorAt(0.0, hi)
        rg.setColorAt(0.35, QColor(255, 255, 255, 36))
        rg.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(QBrush(rg))
        if radius > 0:
            p.drawRoundedRect(rect, radius, radius)
        else:
            p.drawRect(rect)

        # Brushed-metal streaks: faint horizontal lines, only on tiles big enough to show them.
        if rect.width() > 28 and rect.height() > 18 and not container:
            p.setClipRect(rect.adjusted(1, 1, -1, -1))
            step = 3
            y = rect.top() + 2
            i = 0
            while y < rect.bottom() - 1:
                alpha = 16 if i % 2 == 0 else 8
                p.setPen(QPen(QColor(255, 255, 255, alpha), 1))
                p.drawLine(QPointF(rect.left() + 1, y), QPointF(rect.right() - 1, y))
                y += step
                i += 1
            p.setClipping(False)

    # Dark recessed outer border.
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor("#05070B"), 1.2 if depth == 0 else 1.0))
    if radius > 0:
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    else:
        p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))

    # Crisp bright inner bevel on the top and left edges, darker inner shade bottom/right.
    if rect.width() > 4 and rect.height() > 4:
        inset = rect.adjusted(1.5, 1.5, -1.5, -1.5)
        p.setPen(QPen(QColor(255, 255, 255, 150 if not free else 90), 1))
        p.drawLine(QPointF(inset.left(), inset.top()), QPointF(inset.right(), inset.top()))
        p.drawLine(QPointF(inset.left(), inset.top()), QPointF(inset.left(), inset.bottom()))
        p.setPen(QPen(QColor(0, 0, 0, 120), 1))
        p.drawLine(QPointF(inset.left(), inset.bottom()), QPointF(inset.right(), inset.bottom()))
        p.drawLine(QPointF(inset.right(), inset.top()), QPointF(inset.right(), inset.bottom()))
    p.restore()


def draw_shadow_text(p: QPainter, rect: QRectF, flags, text: str, color: QColor = QColor("#FFFFFF")) -> None:
    p.setPen(QColor(0, 0, 0, 190))
    p.drawText(rect.translated(1, 1), flags, text)
    p.setPen(color)
    p.drawText(rect, flags, text)


class TelemetryWorker(QThread):
    volumes_ready = Signal(list)
    disks_ready = Signal(dict)

    def run(self):
        try:
            vols = get_volume_info()
        except Exception:
            vols = []
        self.volumes_ready.emit(vols if isinstance(vols, list) else [])
        try:
            disks = get_disk_info()
        except Exception as exc:
            disks = {"disks": [], "error": str(exc)}
        self.disks_ready.emit(disks)


class LayersWorker(QThread):
    progress = Signal(str)
    layers_ready = Signal(dict)
    layers_partial = Signal(dict)

    def __init__(self, drive, disk_info=None):
        super().__init__()
        self.drive = drive
        self.disk_info = disk_info

    def run(self):
        try:
            def cb(m):
                self.progress.emit(m)
            cb.layer_cb = lambda d: self.layers_partial.emit(d)
            data = get_system_layers(self.drive, progress_cb=cb, disk_info=self.disk_info)
        except Exception as exc:
            data = {"drive": self.drive, "layers": [], "error": str(exc)}
        self.layers_ready.emit(data)


class ScanWorker(QThread):
    progress = Signal(str, object, object)
    scan_done = Signal(object, str)

    def __init__(self, path, max_depth=3, drive_root=None):
        super().__init__()
        self.path = path
        self.max_depth = max_depth
        self.drive_root = drive_root
        self.cancel = threading.Event()

    def run(self):
        def cb(msg, root, stats):
            self.progress.emit(msg, root, stats)
        try:
            root = scan_directory_tree(self.path, max_depth=self.max_depth, progress_cb=cb,
                                       cancel=self.cancel, drive_root=self.drive_root)
            self.scan_done.emit(root, self.path)
        except Exception as exc:
            self.scan_done.emit(None, f"{self.path}|{exc}")


# --- 4. Partition bar widget --------------------------------------------------
class DiskMapWidget(QWidget):
    """Tree of physical disks and partitions with a horizontal partition bar per disk."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.bars = QWidget()
        self.bars.setMinimumHeight(10)
        self.bars_layout = QVBoxLayout(self.bars)
        self.bars_layout.setContentsMargins(4, 2, 4, 2)
        self.bars_layout.setSpacing(6)
        lay.addWidget(self.bars)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["Disk / Partition", "Type", "Size", "Offset", "Volume"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, 5):
            hdr.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        lay.addWidget(self.tree, 1)
        self.status = QLabel("Reading physical disks…")
        self.status.setObjectName("Muted")
        lay.addWidget(self.status)

    def set_disks(self, info):
        disks = info.get("disks", []) if isinstance(info, dict) else []
        while self.bars_layout.count():
            item = self.bars_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.tree.clear()
        for d in disks:
            bar = _PartitionBar(d)
            self.bars_layout.addWidget(bar)
            boot = "  ·  Boot disk" if d.get("is_boot") else ""
            top = QTreeWidgetItem([
                f"Disk {d['number']}  {d['model']}",
                f"{d['bus_type']} · {d['partition_style']}",
                format_bytes(d["size"]),
                d.get("health", ""),
                boot.strip(" ·"),
            ])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            for p in d.get("partitions", []):
                letter = p.get("drive_letter") or ""
                label = p.get("label") or ""
                vol = (letter + (" " + label if label else "")).strip()
                num = "" if p.get("partition_number") is None else f"Partition {p['partition_number']}  "
                child = QTreeWidgetItem([
                    "    " + num + p.get("type", ""),
                    p.get("filesystem") or p.get("type", ""),
                    format_bytes(p.get("size")),
                    format_bytes(p.get("offset")),
                    vol,
                ])
                color = PARTITION_COLORS.get(p.get("type"), None)
                if color is None:
                    color = "#3E8BFF" if letter else "#2FBF8F"
                child.setForeground(1, QBrush(QColor(color)))
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)
        n_parts = sum(len([p for p in d.get("partitions", []) if not p.get("unallocated")]) for d in disks)
        self.status.setText(f"{len(disks)} physical disks · {n_parts} partitions" if disks
                            else "Physical disk information unavailable")


class _PartitionBar(QWidget):
    def __init__(self, disk):
        super().__init__()
        self.disk = disk
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMouseTracking(True)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        d = self.disk
        p.setPen(QColor(TEXT))
        f = QFont("Segoe UI", 8)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, self.width(), 14), Qt.AlignLeft | Qt.AlignVCenter,
                   f"Disk {d['number']}  {d['model']}  ·  {d['bus_type']}  ·  {d['partition_style']}  ·  {format_bytes(d['size'])}")
        rect = QRectF(0, 17, self.width(), 20)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1B2130"))
        p.drawRoundedRect(rect, 4, 4)
        total = max(d.get("size") or 1, 1)
        small = QFont("Segoe UI", 7)
        p.setFont(small)
        fm = QFontMetrics(small)
        for part in d.get("partitions", []):
            x = rect.left() + rect.width() * (part.get("offset", 0) / total)
            w = rect.width() * (part.get("size", 0) / total)
            if w < 1.5:
                w = 1.5
            t = part.get("type", "")
            color = PARTITION_COLORS.get(t)
            if color is None:
                color = "#3E8BFF" if part.get("drive_letter") else "#2FBF8F"
            tile = QRectF(x, rect.top(), w, rect.height())
            paint_metallic_tile(p, tile, color, free=(t == "Unallocated"))
            label = part.get("drive_letter") or t
            if w > fm.horizontalAdvance(label) + 8:
                p.setFont(small)
                draw_shadow_text(p, tile, Qt.AlignCenter, label, QColor("#FFFFFF"))
        p.end()


# --- 5. System layer cards ----------------------------------------------------
class LayerCard(QFrame):
    def __init__(self, name, category):
        super().__init__()
        self.setObjectName("Panel")
        self.color = CATEGORY_COLORS.get(category, "#6C7A92")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(10)
        self.strip = QFrame()
        self.strip.setFixedWidth(5)
        self.strip.setStyleSheet(f"background: {self.color}; border-radius: 2px;")
        lay.addWidget(self.strip)
        col = QVBoxLayout()
        col.setSpacing(1)
        head = QHBoxLayout()
        self.name = QLabel(name)
        self.name.setStyleSheet("font-weight: 600; color: #FFFFFF; background: transparent;")
        self.size = QLabel("Measuring…")
        self.size.setStyleSheet(f"font-weight: 700; color: {self.color}; background: transparent;")
        self.size.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        head.addWidget(self.name)
        head.addStretch(1)
        head.addWidget(self.size)
        col.addLayout(head)
        self.details = QLabel("")
        self.details.setObjectName("Muted")
        self.details.setWordWrap(False)
        self.details.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        col.addWidget(self.details)
        lay.addLayout(col, 1)

    def set_layer(self, layer):
        size = layer.get("size")
        if size is None:
            self.size.setText(layer.get("status") or "Unavailable")
        else:
            self.size.setText(format_bytes(size))
        details = list(layer.get("details") or [])
        if layer.get("size") is None and details and details[0].endswith(layer.get("status") or ""):
            details = details[1:] or details
        self.details.setText("   ·   ".join(details))
        self.details.setToolTip(chr(10).join(details))

class SystemLayersPanel(QWidget):
    ORDER = [
        ("boot", "Bootloader & EFI", "Boot & EFI"),
        ("kernel", "Windows Kernel & Drivers", "Kernel & Drivers"),
        ("winsxs", "WinSxS Component Store", "WinSxS"),
        ("virtual_memory", "Virtual Memory & Hibernation", "Virtual Memory"),
        ("shadow", "Shadow Copies / System Volume Info", "Other"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.cards = {}
        for key, name, cat in self.ORDER:
            card = LayerCard(name, cat)
            self.cards[key] = card
            lay.addWidget(card)
        lay.addStretch(1)
        self.status = QLabel("Measuring system layers…")
        self.status.setObjectName("Muted")
        lay.addWidget(self.status)

    def set_layers(self, data):
        for layer in data.get("layers", []):
            card = self.cards.get(layer.get("key"))
            if card:
                card.set_layer(layer)
        if data.get("layers"):
            self.status.setText(f"System layers on {data.get('drive', '')} · measured from disk")
        else:
            self.status.setText("System layer data unavailable")

    def set_status(self, text):
        self.status.setText(text)


# --- 6. Treemap widget --------------------------------------------------------
class TreemapWidget(QWidget):
    drill_requested = Signal(str)
    context_requested = Signal(str, object)
    tile_selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(QSize(400, 260))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.node = None
        self.items = []  # list of dicts with rect, node, depth, color, parent_size
        self.hover = None
        self.free_bytes = 0
        self.volume_total = 0
        self.show_free = False
        self.message = "Preparing storage map…"
        self.legend_h = 26

    def set_node(self, node, free_bytes=0, volume_total=0, show_free=False):
        self.node = node
        self.free_bytes = free_bytes
        self.volume_total = volume_total
        self.show_free = show_free
        self.hover = None
        self._layout()
        self.update()

    def resizeEvent(self, event):
        self._layout()
        super().resizeEvent(event)

    def _children_for(self, node):
        kids = [c for c in list(node.children) if c.size > 0]
        kids.sort(key=lambda c: c.size, reverse=True)
        return kids

    def _layout(self):
        self.items = []
        if self.node is None:
            return
        area = QRectF(4, self.legend_h + 4, max(self.width() - 8, 10), max(self.height() - self.legend_h - 8, 10))
        entries = self._children_for(self.node)
        values = [float(c.size) for c in entries]
        free_marker = None
        if self.show_free and self.free_bytes > 0:
            free_marker = ScanNode("Free Space", "", False, "Free Space")
            free_marker.size = self.free_bytes
            entries = entries + [free_marker]
            values.append(float(self.free_bytes))
        if not entries:
            return
        rects = squarify(values, area.x(), area.y(), area.width(), area.height())
        parent_total = sum(values)
        for child, r in zip(entries, rects):
            x, y, w, h = r
            if w < 1 or h < 1:
                continue
            rect = QRectF(x, y, w, h)
            base = CATEGORY_COLORS.get(child.category, CATEGORY_COLORS["Other"])
            self.items.append({"rect": rect, "node": child, "depth": 0, "color": base,
                               "parent_size": parent_total, "header": False})
            if child.is_dir and child.children and w > 70 and h > 50:
                header = 18 if h > 60 else 0
                inner = QRectF(x + 3, y + 3 + header, w - 6, h - 6 - header)
                if header:
                    self.items[-1]["header"] = True
                if inner.width() > 8 and inner.height() > 8:
                    grand = self._children_for(child)
                    if len(grand) > 60:
                        grand = grand[:60]
                    if grand:
                        gvals = [float(g.size) for g in grand]
                        grects = squarify(gvals, inner.x(), inner.y(), inner.width(), inner.height())
                        gtotal = sum(gvals) or 1
                        for g, gr in zip(grand, grects):
                            gx, gy, gw, gh = gr
                            if gw < 1 or gh < 1:
                                continue
                            gcolor = CATEGORY_COLORS.get(g.category, base)
                            self.items.append({"rect": QRectF(gx, gy, gw, gh), "node": g, "depth": 1,
                                               "color": gcolor, "parent_size": gtotal, "header": False,
                                               "container": child})

    def _hit(self, pos):
        # Prefer the deepest (later drawn) item.
        for item in reversed(self.items):
            if item["rect"].contains(pos):
                return item
        return None

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(PANEL))
        self._paint_legend(p)
        if not self.items:
            p.setPen(QColor(MUTED))
            p.setFont(QFont("Segoe UI", 12))
            p.drawText(self.rect().adjusted(0, self.legend_h, 0, 0), Qt.AlignCenter, self.message)
            p.end()
            return
        label_font = QFont("Segoe UI", 8)
        header_font = QFont("Segoe UI", 8)
        header_font.setBold(True)
        for item in self.items:
            node = item["node"]
            rect = item["rect"]
            container = item["depth"] == 0 and node.is_dir and bool(node.children) and item.get("header")
            paint_metallic_tile(
                p, rect, item["color"], depth=item["depth"],
                container=container, free=(node.category == "Free Space"),
            )
            self._paint_label(p, item, label_font, header_font)
        selected = getattr(self, "selected_path", "")
        if selected:
            for item in self.items:
                if item["node"].path and os.path.normcase(item["node"].path) == os.path.normcase(selected):
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(QColor("#9FD0FF"), 2))
                    p.drawRect(item["rect"].adjusted(1, 1, -1, -1))
                    break
        if self.hover is not None:
            hr = self.hover["rect"].adjusted(1, 1, -1, -1)
            glow = QColor("#F4F7FF")
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(180, 210, 255, 70), 5))
            p.drawRect(hr)
            p.setPen(QPen(glow, 2))
            p.drawRect(hr)
        p.end()

    def _paint_label(self, p, item, label_font, header_font):
        node = item["node"]
        rect = item["rect"]
        if item["depth"] == 0 and item.get("header"):
            p.setFont(header_font)
            fm = QFontMetrics(header_font)
            text = f"{node.name}   {format_bytes(node.size)}"
            if fm.horizontalAdvance(text) > rect.width() - 10:
                text = node.name
            draw_shadow_text(p, QRectF(rect.x() + 6, rect.y() + 2, rect.width() - 10, 17),
                             Qt.AlignLeft | Qt.AlignVCenter, fm.elidedText(text, Qt.ElideRight, int(rect.width() - 10)),
                             QColor("#F7F9FF"))
            return
        if rect.width() < 46 or rect.height() < 16:
            return
        p.setFont(label_font)
        fm = QFontMetrics(label_font)
        name = node.name
        size = format_bytes(node.size)
        avail = int(rect.width() - 8)
        if rect.height() >= 32 and fm.horizontalAdvance(name) <= avail:
            draw_shadow_text(p, QRectF(rect.x() + 4, rect.y() + 2, avail, rect.height() / 2),
                             Qt.AlignLeft | Qt.AlignBottom, name, QColor("#FFFFFF"))
            draw_shadow_text(p, QRectF(rect.x() + 4, rect.y() + rect.height() / 2, avail, rect.height() / 2),
                             Qt.AlignLeft | Qt.AlignTop, size, QColor("#E6ECF7"))
        else:
            text = name if fm.horizontalAdvance(name) <= avail else fm.elidedText(name, Qt.ElideRight, avail)
            if fm.horizontalAdvance(name) > avail and rect.width() < 60:
                return
            draw_shadow_text(p, rect.adjusted(4, 0, -4, 0), Qt.AlignLeft | Qt.AlignVCenter, text, QColor("#FFFFFF"))

    def _paint_legend(self, p):
        f = QFont("Segoe UI", 8)
        p.setFont(f)
        fm = QFontMetrics(f)
        x = 8
        y = 6
        for cat, color in CATEGORY_COLORS.items():
            w = 12 + 6 + fm.horizontalAdvance(cat) + 14
            if x + w > self.width():
                break
            paint_metallic_tile(p, QRectF(x, y + 3, 12, 12), color, free=(cat == "Free Space"), radius=2)
            p.setPen(QColor("#C9D1E0"))
            p.drawText(QRectF(x + 18, y, w, 18), Qt.AlignLeft | Qt.AlignVCenter, cat)
            x += w

    def mouseMoveEvent(self, event):
        item = self._hit(event.position())
        if item is not self.hover:
            self.hover = item
            self.update()
        if item is not None:
            node = item["node"]
            pct = 100.0 * node.size / item["parent_size"] if item["parent_size"] else 0.0
            path = node.path or node.name
            extra = ""
            if node.is_dir:
                extra = f"<br>Files: {node.files:,}<br><i>Click to open this folder</i>"
            html = (f"<b>{node.name}</b><br>Path: {path}<br>Category: {node.category}"
                    f"<br>Size: {format_bytes(node.size)} ({node.size:,} bytes)"
                    f"<br>Share of view: {pct:.1f}%{extra}")
            QToolTip.showText(event.globalPosition().toPoint(), html, self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.hover = None
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            item = self._hit(event.position())
            if item is not None:
                node = item["node"]
                if node.category == "Free Space":
                    return
                target = node if node.is_dir else None
                if target is None and item.get("container") is not None:
                    target = item.get("container")
                if target is not None and target.is_dir:
                    self.drill_requested.emit(target.path)
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):
        item = self._hit(event.pos())
        if item is None:
            return
        node = item["node"]
        if node.category == "Free Space" or not node.path:
            return
        self.tile_selected.emit(node.path)
        self.context_requested.emit(node.path, event.globalPos())



# --- 7. MainWindow ------------------------------------------------------------
def _panel(title):
    frame = QFrame()
    frame.setObjectName("Panel")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(10, 8, 10, 8)
    lay.setSpacing(6)
    lbl = QLabel(title)
    lbl.setObjectName("PanelTitle")
    lay.addWidget(lbl)
    return frame, lay


def open_in_explorer(path: str) -> None:
    if not path:
        return
    try:
        if os.path.isdir(path):
            subprocess.Popen(["explorer", os.path.normpath(path)])
        else:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    except OSError:
        pass


def open_terminal_here(path: str) -> None:
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    if not folder:
        return
    try:
        subprocess.Popen(["cmd.exe", "/K", "cd", "/d", folder], creationflags=0x00000010)
    except OSError:
        pass


class ShareBarDelegate(QStyledItemDelegate):
    """Draws a metallic horizontal share bar for percentage columns."""

    def __init__(self, color="#3B78D8", parent=None):
        super().__init__(parent)
        self.color = color

    def paint(self, painter, option, index):
        value = index.data(Qt.UserRole)
        if value is None:
            super().paint(painter, option, index)
            return
        painter.save()
        if option.state & QStyle.State_Selected:
            painter.fillRect(option.rect, QColor("#243352"))
        rect = QRectF(option.rect).adjusted(4, 5, -4, -5)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#1B2130"))
        painter.drawRoundedRect(rect, 3, 3)
        label_pct = max(0.0, min(100.0, float(value)))
        scaled = index.data(Qt.UserRole + 1)
        pct = label_pct if scaled is None else max(0.0, min(100.0, float(scaled)))
        fill = QRectF(rect.left(), rect.top(), rect.width() * pct / 100.0, rect.height())
        if fill.width() > 1:
            paint_metallic_tile(painter, fill, self.color, radius=3)
        painter.setFont(QFont("Segoe UI", 8))
        label_rect = QRectF(option.rect).adjusted(8, 0, -6, 0)
        painter.setPen(QColor(0, 0, 0, 170))
        painter.drawText(label_rect.translated(1, 1), Qt.AlignLeft | Qt.AlignVCenter, f"{label_pct:.1f}%")
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(label_rect, Qt.AlignLeft | Qt.AlignVCenter, f"{label_pct:.1f}%")
        painter.restore()



def asset_path(name: str) -> str:
    """Resolve a bundled asset for source runs and frozen PyInstaller builds."""
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "assets", name))
        candidates.append(os.path.join(os.path.dirname(sys.executable), "assets", name))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "assets", name))
    candidates.append(os.path.join(BASE_DIR, "assets", name))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return candidates[0]


def logo_pixmap(height: int) -> QPixmap:
    pix = QPixmap(asset_path("skny_labs_logo_dark_ui.png"))
    if pix.isNull():
        return pix
    return pix.scaledToHeight(height, Qt.SmoothTransformation)


class BrandBadge(QLabel):
    """Official SKNY LABS logo, transparent, with LABS lifted for the dark header."""

    def __init__(self, height: int = 52, parent=None):
        super().__init__(parent)
        self.setObjectName("BrandLogo")
        pix = logo_pixmap(height)
        if not pix.isNull():
            self.setPixmap(pix)
            self.setFixedSize(pix.size())
        else:
            self.setText("SKNY LABS")
            self.setFixedHeight(height)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background: transparent; border: none;")


class MainWindow(QMainWindow):
    def __init__(self, autoload: bool = True):
        super().__init__()
        self.setWindowTitle("SKNY LABS Storage Atlas - Windows Storage Visualizer")
        icon_file = asset_path("skny_labs.ico")
        if os.path.isfile(icon_file):
            self.setWindowIcon(QIcon(icon_file))
        self.resize(1680, 1000)
        self.volumes = []
        self.disk_info = {"disks": []}
        self.layers_data = {}
        self.inventory = {}
        self.current_drive = "C:\\"
        self.scan_root = None
        self.view_node = None
        self.view_path = None
        self.history = []
        self.scan_worker = None
        self.detail_worker = None
        self.layers_worker = None
        self.telemetry_worker = None
        self.inventory_worker = None
        self.dup_worker = None
        self.bloat_worker = None
        self.scan_started = 0.0
        self.scanning = False
        self._last_refresh = 0.0
        self._layers_need_disks = False
        self._tree_items = {}
        self._build_ui()
        if autoload:
            QTimer.singleShot(150, self.load_telemetry)

    # ---------------- UI ----------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        top = QFrame()
        top.setObjectName("TopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(14, 8, 14, 8)
        tl.setSpacing(10)
        tl.addWidget(BrandBadge())
        brand = QVBoxLayout()
        brand.setSpacing(0)
        title = QLabel("STORAGE ATLAS")
        title.setObjectName("Title")
        sub = QLabel(f"{atlas_features.APP_VERSION} · Open Source · Windows Storage Visualizer")
        sub.setObjectName("Subtitle")
        brand.addWidget(title)
        brand.addWidget(sub)
        tl.addLayout(brand)
        tl.addSpacing(14)
        self.drive_combo = QComboBox()
        self.drive_combo.addItem("Reading drives…")
        self.drive_combo.setEnabled(False)
        tl.addWidget(self.drive_combo)
        self.rescan_btn = QPushButton("Rescan Drive")
        self.rescan_btn.setObjectName("Primary")
        self.rescan_btn.clicked.connect(self.rescan)
        tl.addWidget(self.rescan_btn)
        self.export_btn = QPushButton("Export Report")
        self.export_btn.clicked.connect(self.export_report)
        tl.addWidget(self.export_btn)
        self.github_btn = QPushButton("GitHub")
        self.github_btn.setToolTip(atlas_features.GITHUB_PROFILE_URL)
        self.github_btn.clicked.connect(self.open_github_profile)
        tl.addWidget(self.github_btn)
        tl.addStretch(1)
        prog_col = QVBoxLayout()
        prog_col.setSpacing(2)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedWidth(260)
        self.status = QLabel("Starting…")
        self.status.setObjectName("Muted")
        self.status.setAlignment(Qt.AlignRight)
        prog_col.addWidget(self.progress)
        prog_col.addWidget(self.status)
        tl.addLayout(prog_col)
        outer.addWidget(top)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        outer.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_map_tab(), "Storage Map")
        self.tabs.addTab(self._build_files_tab(), "Top Files && Types")
        self.tabs.addTab(self._build_tools_tab(), "Bonus Pro Tools")

    def _build_map_tab(self):
        page = QWidget()
        lay = QHBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        split = QSplitter(Qt.Horizontal)

        tree_frame, tree_lay = _panel("Folder Tree")
        self.folder_tree = QTreeWidget()
        self.folder_tree.setColumnCount(5)
        self.folder_tree.setHeaderLabels(["Folder", "Size", "Share", "% of Parent", "Files"])
        self.folder_tree.setAlternatingRowColors(True)
        self.folder_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for i in range(1, 5):
            self.folder_tree.header().setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.folder_tree.setColumnWidth(2, 150)
        self.folder_tree.setItemDelegateForColumn(2, ShareBarDelegate("#3B78D8", self.folder_tree))
        self.folder_tree.itemClicked.connect(self.on_tree_clicked)
        self.folder_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.folder_tree.customContextMenuRequested.connect(self.on_tree_context)
        tree_lay.addWidget(self.folder_tree, 1)
        split.addWidget(tree_frame)

        right = QSplitter(Qt.Vertical)
        upper = QSplitter(Qt.Horizontal)
        disk_frame, disk_lay = _panel("Physical Disk & Partition Table Map")
        self.disk_map = DiskMapWidget()
        disk_lay.addWidget(self.disk_map, 1)
        upper.addWidget(disk_frame)
        layers_frame, layers_lay = _panel("System & Kernel Allocation")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.layers_panel = SystemLayersPanel()
        scroll.setWidget(self.layers_panel)
        layers_lay.addWidget(scroll, 1)
        upper.addWidget(layers_frame)
        upper.setSizes([900, 560])
        right.addWidget(upper)

        lower, lower_lay = _panel("Metallic Cushion Treemap")
        self.treemap_title = lower_lay.itemAt(0).widget()
        nav = QHBoxLayout()
        self.back_btn = QPushButton("◀  Back")
        self.back_btn.setEnabled(False)
        self.back_btn.clicked.connect(self.go_back)
        nav.addWidget(self.back_btn)
        self.crumb = QLabel("")
        self.crumb.setObjectName("Crumb")
        nav.addWidget(self.crumb, 1)
        lower_lay.addLayout(nav)
        self.treemap = TreemapWidget()
        self.treemap.drill_requested.connect(self.drill_into)
        self.treemap.context_requested.connect(self.show_path_menu)
        lower_lay.addWidget(self.treemap, 1)
        self.footer = QLabel("")
        self.footer.setObjectName("Muted")
        lower_lay.addWidget(self.footer)
        right.addWidget(lower)
        right.setSizes([300, 640])
        split.addWidget(right)
        split.setSizes([420, 1400])
        lay.addWidget(split)
        return page

    def _build_files_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        self.files_status = QLabel("File analysis starts after the drive scan.")
        self.files_status.setObjectName("Muted")
        lay.addWidget(self.files_status)
        split = QSplitter(Qt.Horizontal)
        left, left_lay = _panel("Top 100 Largest Files")
        self.top_table = QTableWidget(0, 6)
        self.top_table.setHorizontalHeaderLabels(["File", "Size", "% of Drive", "Type", "Modified", "Full Path"])
        self.top_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.top_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.top_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.top_table.setAlternatingRowColors(True)
        self.top_table.verticalHeader().setVisible(False)
        self.top_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.top_table.customContextMenuRequested.connect(lambda pos: self._table_context(self.top_table, 5, pos))
        left_lay.addWidget(self.top_table, 1)
        split.addWidget(left)

        right = QSplitter(Qt.Vertical)
        ext_frame, ext_lay = _panel("File Extension Breakdown")
        self.ext_table = QTableWidget(0, 4)
        self.ext_table.setHorizontalHeaderLabels(["Extension", "Share", "Total Size", "Files"])
        self.ext_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.ext_table.setItemDelegateForColumn(1, ShareBarDelegate("#1FA37A", self.ext_table))
        self.ext_table.setColumnWidth(1, 220)
        self.ext_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.ext_table.verticalHeader().setVisible(False)
        self.ext_table.setAlternatingRowColors(True)
        ext_lay.addWidget(self.ext_table, 1)
        right.addWidget(ext_frame)
        age_frame, age_lay = _panel("File Age Distribution")
        self.age_table = QTableWidget(0, 4)
        self.age_table.setHorizontalHeaderLabels(["Age", "Share", "Total Size", "Files"])
        self.age_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.age_table.setItemDelegateForColumn(1, ShareBarDelegate("#D9A12B", self.age_table))
        self.age_table.setColumnWidth(1, 220)
        self.age_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.age_table.verticalHeader().setVisible(False)
        age_lay.addWidget(self.age_table, 1)
        right.addWidget(age_frame)
        right.setSizes([600, 260])
        split.addWidget(right)
        split.setSizes([1000, 760])
        lay.addWidget(split, 1)
        return page

    def _build_tools_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(10, 10, 10, 10)
        split = QSplitter(Qt.Horizontal)

        dup_frame, dup_lay = _panel("Duplicate File Hunter")
        row = QHBoxLayout()
        self.dup_btn = QPushButton("Find Duplicates on Current Drive")
        self.dup_btn.setObjectName("Primary")
        self.dup_btn.clicked.connect(self.run_duplicates)
        row.addWidget(self.dup_btn)
        self.dup_folder_btn = QPushButton("Choose Folder…")
        self.dup_folder_btn.clicked.connect(self.run_duplicates_folder)
        row.addWidget(self.dup_folder_btn)
        row.addStretch(1)
        dup_lay.addLayout(row)
        self.dup_status = QLabel("Groups files by exact size, then partial and full SHA-256. Nothing is deleted.")
        self.dup_status.setObjectName("Muted")
        dup_lay.addWidget(self.dup_status)
        self.dup_tree = QTreeWidget()
        self.dup_tree.setColumnCount(3)
        self.dup_tree.setHeaderLabels(["Duplicate Group / File", "Size", "Copies"])
        self.dup_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.dup_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.dup_tree.customContextMenuRequested.connect(self.on_dup_context)
        dup_lay.addWidget(self.dup_tree, 1)
        split.addWidget(dup_frame)

        right = QSplitter(Qt.Vertical)
        bloat_frame, bloat_lay = _panel("Safe Space-Reclaim / Bloat Advisor")
        brow = QHBoxLayout()
        self.bloat_btn = QPushButton("Audit Reclaimable Space")
        self.bloat_btn.clicked.connect(self.run_bloat)
        brow.addWidget(self.bloat_btn)
        self.bloat_open_btn = QPushButton("Open Folder")
        self.bloat_open_btn.clicked.connect(self.open_bloat_folder)
        brow.addWidget(self.bloat_open_btn)
        brow.addStretch(1)
        bloat_lay.addLayout(brow)
        self.bloat_status = QLabel("Read-only audit of caches and temporary folders.")
        self.bloat_status.setObjectName("Muted")
        bloat_lay.addWidget(self.bloat_status)
        self.bloat_table = QTableWidget(0, 5)
        self.bloat_table.setHorizontalHeaderLabels(["Location", "Size", "Files", "Status", "Path"])
        self.bloat_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.bloat_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.bloat_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.bloat_table.verticalHeader().setVisible(False)
        bloat_lay.addWidget(self.bloat_table, 1)
        right.addWidget(bloat_frame)

        snap_frame, snap_lay = _panel("Snapshot Diff — What Grew Since Last Scan?")
        srow = QHBoxLayout()
        self.snap_save_btn = QPushButton("Save Snapshot")
        self.snap_save_btn.clicked.connect(self.save_snapshot)
        srow.addWidget(self.snap_save_btn)
        self.snap_cmp_btn = QPushButton("Compare to Snapshot")
        self.snap_cmp_btn.clicked.connect(self.compare_snapshot)
        srow.addWidget(self.snap_cmp_btn)
        srow.addStretch(1)
        snap_lay.addLayout(srow)
        self.snap_status = QLabel("Snapshots are saved to %LOCALAPPDATA%\\SKNY-Storage-Atlas\\snapshots.")
        self.snap_status.setObjectName("Muted")
        snap_lay.addWidget(self.snap_status)
        self.snap_table = QTableWidget(0, 4)
        self.snap_table.setHorizontalHeaderLabels(["Folder", "Before", "After", "Change"])
        self.snap_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.snap_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.snap_table.verticalHeader().setVisible(False)
        snap_lay.addWidget(self.snap_table, 1)
        right.addWidget(snap_frame)
        split.addWidget(right)
        split.setSizes([860, 860])
        lay.addWidget(split, 1)
        return page

    def open_github_profile(self):
        QDesktopServices.openUrl(QUrl(atlas_features.GITHUB_PROFILE_URL))

    # ---------------- Telemetry ----------------
    def load_telemetry(self):
        self.status.setText("Reading drives and partition tables…")
        self.start_layers()
        self.telemetry_worker = TelemetryWorker()
        self.telemetry_worker.volumes_ready.connect(self.on_volumes)
        self.telemetry_worker.disks_ready.connect(self.on_disks)
        self.telemetry_worker.start()

    def on_volumes(self, vols):
        self.volumes = vols
        self.drive_combo.blockSignals(True)
        self.drive_combo.clear()
        for v in vols:
            self.drive_combo.addItem(v["display"], v["drive"])
        self.drive_combo.setEnabled(bool(vols))
        idx = 0
        for i, v in enumerate(vols):
            if v["drive"].upper().startswith("C:"):
                idx = i
        if vols:
            self.drive_combo.setCurrentIndex(idx)
            self.current_drive = vols[idx]["drive"]
        self.drive_combo.blockSignals(False)
        if not getattr(self, "_drive_connected", False):
            self.drive_combo.currentIndexChanged.connect(self.on_drive_changed)
            self._drive_connected = True
        if vols:
            self.start_scan(self.current_drive)

    def on_disks(self, info):
        self.disk_info = info
        self.disk_map.set_disks(info)
        if self.layers_worker is not None and self.layers_worker.isFinished() and self._layers_need_disks:
            self._layers_need_disks = False
            self.layers_worker = None
            self.start_layers()

    def start_layers(self):
        if self.layers_worker is not None and self.layers_worker.isRunning():
            return
        self.layers_worker = LayersWorker("C:\\", self.disk_info if self.disk_info.get("disks") else None)
        self.layers_worker.progress.connect(self.layers_panel.set_status)
        self.layers_worker.layers_ready.connect(self.on_layers)
        self.layers_worker.layers_partial.connect(self.layers_panel.set_layers)
        self.layers_worker.start()

    def on_layers(self, data):
        self.layers_data = data
        self.layers_panel.set_layers(data)

    def on_drive_changed(self, index):
        drive = self.drive_combo.itemData(index)
        if drive:
            self.start_scan(drive)

    def current_volume(self):
        for v in self.volumes:
            if v["drive"].upper() == self.current_drive.upper():
                return v
        return None

    # ---------------- Scanning ----------------
    def rescan(self):
        self.start_scan(self.current_drive)

    def start_scan(self, drive):
        if self.scan_worker is not None and self.scan_worker.isRunning():
            self.scan_worker.cancel.set()
        self.current_drive = drive
        self.history = []
        self.scan_root = None
        self.view_node = None
        self.view_path = drive
        self.scanning = True
        self.scan_started = time.time()
        self.treemap.message = f"Scanning {drive}…"
        self.treemap.set_node(None)
        self.progress.setRange(0, 0)
        self.status.setText(f"Scanning {drive}…")
        self.rescan_btn.setEnabled(False)
        self._update_crumbs()
        worker = ScanWorker(drive, max_depth=3, drive_root=drive)
        worker.progress.connect(self.on_scan_progress)
        worker.scan_done.connect(self.on_scan_done)
        self.scan_worker = worker
        worker.start()

    def on_scan_progress(self, msg, root, stats):
        if self.sender() is not self.scan_worker:
            return
        self.status.setText(msg)
        now = time.time()
        if now - self._last_refresh > 1.2 and not self.history and root is not None:
            self._last_refresh = now
            self.view_node = root
            self._refresh_treemap()

    def on_scan_done(self, root, path):
        if self.sender() is not self.scan_worker:
            return
        self.scanning = False
        self.rescan_btn.setEnabled(True)
        self.progress.setRange(0, 1)
        self.progress.setValue(1)
        if root is None:
            self.status.setText(f"Scan could not finish: {path.split('|', 1)[-1]}")
            return
        self.scan_root = root
        if not self.history:
            self.view_node = root
            self.view_path = root.path
        elapsed = time.time() - self.scan_started
        vol = self.current_volume()
        extra = ""
        if vol:
            extra = f" · {format_bytes(vol['used_bytes'])} used of {format_bytes(vol['total_bytes'])}"
        self.status.setText(f"Scan complete · {root.files:,} files · {format_bytes(root.size)} mapped{extra} · {elapsed:.0f}s")
        self._refresh_treemap()
        self._update_crumbs()
        self.populate_folder_tree()
        self.start_inventory(root.path)

    def _refresh_treemap(self):
        node = self.view_node
        if node is None:
            return
        vol = self.current_volume()
        at_root = (self.scan_root is not None and node is self.scan_root) or (self.scan_root is None and not self.history)
        free = vol["free_bytes"] if (vol and at_root) else 0
        self.treemap.set_node(node, free_bytes=free, volume_total=vol["total_bytes"] if vol else 0, show_free=bool(free))
        self.treemap_title.setText(f"Metallic Cushion Treemap — {node.path}")
        parts = [f"{len([c for c in node.children if c.size > 0])} items", f"{format_bytes(node.size)} mapped",
                 f"{node.files:,} files"]
        if free:
            parts.append(f"{format_bytes(free)} free")
        parts.append("Hover for details · click a folder to open it · right-click for actions")
        self.footer.setText("  ·  ".join(parts))

    def _update_crumbs(self):
        path = self.view_path or self.current_drive
        self.crumb.setText("  ›  ".join([s for s in os.path.normpath(path).split(os.sep) if s]))
        self.back_btn.setEnabled(bool(self.history))

    def drill_into(self, path):
        if not path:
            return
        node = None
        if self.scan_root is not None:
            node = self.scan_root.find_child_dir(path)
        if node is None and self.view_node is not None:
            node = self.view_node.find_child_dir(path)
        if node is not None and not node.is_dir:
            return
        self.history.append((self.view_node, self.view_path))
        self.view_path = path
        self.treemap.selected_path = path
        if node is not None and node.children:
            self.view_node = node
            self._refresh_treemap()
            if node.is_dir and not any(c.is_dir for c in node.children) and node.files > len(node.children):
                self._scan_detail(path)
        else:
            self._scan_detail(path)
        self._update_crumbs()
        self.sync_tree_selection(path)

    def _scan_detail(self, path):
        if self.detail_worker is not None and self.detail_worker.isRunning():
            self.detail_worker.cancel.set()
        self.status.setText(f"Opening {path}…")
        self.progress.setRange(0, 0)
        worker = ScanWorker(path, max_depth=3, drive_root=self.current_drive)
        worker.scan_done.connect(self.on_detail_done)
        self.detail_worker = worker
        worker.start()

    def on_detail_done(self, root, path):
        if self.sender() is not self.detail_worker:
            return
        self.progress.setRange(0, 1)
        self.progress.setValue(1)
        if root is None:
            self.status.setText(f"Could not open {path.split('|', 1)[0]}")
            return
        if os.path.normcase(os.path.normpath(self.view_path or "")) != os.path.normcase(os.path.normpath(root.path)):
            return
        self.view_node = root
        self.status.setText(f"{root.path} · {root.files:,} files · {format_bytes(root.size)}")
        self._refresh_treemap()
        self._update_crumbs()

    def go_back(self):
        if not self.history:
            return
        node, path = self.history.pop()
        self.view_node = node
        self.view_path = path
        if node is None and self.scan_root is not None:
            self.view_node = self.scan_root
        self._refresh_treemap()
        self._update_crumbs()

    # ---------------- Folder tree ----------------
    def populate_folder_tree(self):
        self.folder_tree.clear()
        self._tree_items = {}
        root = self.scan_root
        if root is None:
            return
        top = self._tree_item(root, None)
        self.folder_tree.addTopLevelItem(top)
        self._add_tree_children(top, root)
        top.setExpanded(True)

    def _tree_item(self, node, parent_size):
        pct = 100.0 * node.size / parent_size if parent_size else 100.0
        item = QTreeWidgetItem([node.name, format_bytes(node.size), "", f"{pct:.1f}%", f"{node.files:,}"])
        item.setData(2, Qt.UserRole, pct)
        item.setData(0, Qt.UserRole, node.path)
        item.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        item.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
        item.setTextAlignment(4, Qt.AlignRight | Qt.AlignVCenter)
        self._tree_items[os.path.normcase(os.path.normpath(node.path))] = item
        return item

    def _add_tree_children(self, item, node):
        kids = sorted(list(node.children), key=lambda c: c.size, reverse=True)
        for c in kids:
            if c.size <= 0:
                continue
            child = self._tree_item(c, node.size or 1)
            item.addChild(child)
            if c.is_dir:
                self._add_tree_children(child, c)

    def on_tree_clicked(self, item, column):
        path = item.data(0, Qt.UserRole)
        if not path:
            return
        self.treemap.selected_path = path
        if os.path.isdir(path):
            # Zoom the treemap to this folder.
            self.history = []
            self.drill_into(path) if os.path.normcase(path) != os.path.normcase(self.current_drive) else self._show_root()
        self.treemap.update()

    def _show_root(self):
        self.history = []
        self.view_node = self.scan_root
        self.view_path = self.current_drive
        self._refresh_treemap()
        self._update_crumbs()

    def sync_tree_selection(self, path):
        item = self._tree_items.get(os.path.normcase(os.path.normpath(path)))
        if item is not None:
            self.folder_tree.setCurrentItem(item)
            self.folder_tree.scrollToItem(item)

    def on_tree_context(self, pos):
        item = self.folder_tree.itemAt(pos)
        if item is None:
            return
        path = item.data(0, Qt.UserRole)
        self.show_path_menu(path, self.folder_tree.viewport().mapToGlobal(pos))

    def show_path_menu(self, path, global_pos):
        if not path:
            return
        menu = QMenu(self)
        a_drill = menu.addAction("Drill Into Folder")
        a_open = menu.addAction("Open in File Explorer")
        a_copy = menu.addAction("Copy Full Path")
        a_term = menu.addAction("Open Terminal Here")
        chosen = menu.exec(global_pos)
        if chosen == a_drill and os.path.isdir(path):
            self.drill_into(path)
        elif chosen == a_open:
            open_in_explorer(path)
        elif chosen == a_copy:
            QApplication.clipboard().setText(path)
        elif chosen == a_term:
            open_terminal_here(path)

    def _table_context(self, table, path_col, pos):
        row = table.rowAt(pos.y())
        if row < 0:
            return
        item = table.item(row, path_col)
        if item is None:
            return
        path = item.text()
        menu = QMenu(self)
        a_open = menu.addAction("Open in File Explorer")
        a_copy = menu.addAction("Copy Full Path")
        chosen = menu.exec(table.viewport().mapToGlobal(pos))
        if chosen == a_open:
            open_in_explorer(path)
        elif chosen == a_copy:
            QApplication.clipboard().setText(path)

    # ---------------- Inventory ----------------
    def start_inventory(self, root):
        if self.inventory_worker is not None and self.inventory_worker.isRunning():
            self.inventory_worker.cancel.set()
        self.files_status.setText(f"Analyzing files on {root}…")
        self.inventory_worker = InventoryWorker(root)
        self.inventory_worker.progress.connect(self.files_status.setText)
        self.inventory_worker.done.connect(self.on_inventory)
        self.inventory_worker.start()

    def on_inventory(self, data):
        self.inventory = data or {}
        if not data:
            self.files_status.setText("File analysis could not finish.")
            return
        self.files_status.setText(
            f"{data['root']} · {data['total_files']:,} files · {format_bytes(data['total_bytes'])} · analyzed {data['scanned_at']}")
        top = data.get("top_files", [])
        self.top_table.setRowCount(len(top))
        for r, f in enumerate(top):
            vals = [f["name"], format_bytes(f["size"]), f"{f.get('percent', 0):.2f}%", f["extension"], f.get("modified", ""), f["path"]]
            for c, v in enumerate(vals):
                self.top_table.setItem(r, c, QTableWidgetItem(v))
        self.top_table.resizeColumnsToContents()
        self.top_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        exts = data.get("extensions", [])[:150]
        self.ext_table.setRowCount(len(exts))
        for r, e in enumerate(exts):
            self.ext_table.setItem(r, 0, QTableWidgetItem(e["extension"]))
            bar = QTableWidgetItem("")
            top_pct = exts[0]["percent"] if exts and exts[0]["percent"] else 100.0
            bar.setData(Qt.UserRole, e["percent"])
            bar.setData(Qt.UserRole + 1, 100.0 * e["percent"] / top_pct)
            self.ext_table.setItem(r, 1, bar)
            self.ext_table.setItem(r, 2, QTableWidgetItem(format_bytes(e["size"])))
            self.ext_table.setItem(r, 3, QTableWidgetItem(f"{e['files']:,}"))
        ages = data.get("ages", [])
        self.age_table.setRowCount(len(ages))
        for r, a in enumerate(ages):
            self.age_table.setItem(r, 0, QTableWidgetItem(a["bucket"]))
            bar = QTableWidgetItem("")
            bar.setData(Qt.UserRole, a["percent"])
            self.age_table.setItem(r, 1, bar)
            self.age_table.setItem(r, 2, QTableWidgetItem(format_bytes(a["size"])))
            self.age_table.setItem(r, 3, QTableWidgetItem(f"{a['files']:,}"))

    # ---------------- Pro tools ----------------
    def run_duplicates(self):
        self._start_dup(self.current_drive)

    def run_duplicates_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose Folder", self.current_drive)
        if folder:
            self._start_dup(folder)

    def _start_dup(self, root):
        if self.dup_worker is not None and self.dup_worker.isRunning():
            return
        self.dup_btn.setEnabled(False)
        self.dup_status.setText(f"Searching for duplicates in {root}…")
        self.dup_worker = DupWorker(root)
        self.dup_worker.progress.connect(self.dup_status.setText)
        self.dup_worker.done.connect(self.on_duplicates)
        self.dup_worker.start()

    def on_duplicates(self, data):
        self.dup_btn.setEnabled(True)
        self.dup_tree.clear()
        groups = data.get("groups", [])
        self.dup_status.setText(
            f"{data.get('root')} · {len(groups)} duplicate groups · {format_bytes(data.get('wasted', 0))} wasted · nothing is deleted")
        for g in groups[:500]:
            top = QTreeWidgetItem([f"{os.path.basename(g['paths'][0])}  ·  {format_bytes(g['wasted'])} wasted",
                                   format_bytes(g["size"]), str(g["count"])])
            for p in g["paths"]:
                top.addChild(QTreeWidgetItem([p, format_bytes(g["size"]), ""]))
            self.dup_tree.addTopLevelItem(top)

    def on_dup_context(self, pos):
        item = self.dup_tree.itemAt(pos)
        if item is None:
            return
        path = item.text(0)
        if not os.path.exists(path):
            return
        menu = QMenu(self)
        a_open = menu.addAction("Open in File Explorer")
        a_copy = menu.addAction("Copy Full Path")
        chosen = menu.exec(self.dup_tree.viewport().mapToGlobal(pos))
        if chosen == a_open:
            open_in_explorer(path)
        elif chosen == a_copy:
            QApplication.clipboard().setText(path)

    def run_bloat(self):
        if self.bloat_worker is not None and self.bloat_worker.isRunning():
            return
        self.bloat_status.setText("Auditing reclaimable locations…")
        self.bloat_worker = BloatWorker()
        self.bloat_worker.progress.connect(self.bloat_status.setText)
        self.bloat_worker.done.connect(self.on_bloat)
        self.bloat_worker.start()

    def on_bloat(self, data):
        rows = data.get("rows", [])
        self.bloat_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            vals = [row["name"], format_bytes(row.get("size", 0)), f"{row.get('files', 0):,}", row.get("status", ""), row["path"]]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if c == 0:
                    item.setToolTip(row.get("note", ""))
                self.bloat_table.setItem(r, c, item)
        self.bloat_table.resizeColumnsToContents()
        self.bloat_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.bloat_status.setText(f"Reclaimable in caches and temporary folders: {format_bytes(data.get('reclaimable', 0))} · read-only audit")

    def open_bloat_folder(self):
        row = self.bloat_table.currentRow()
        if row < 0:
            return
        item = self.bloat_table.item(row, 4)
        if item:
            open_in_explorer(item.text())

    def save_snapshot(self):
        if not self.inventory.get("folders"):
            self.snap_status.setText("Wait for file analysis to finish before saving a snapshot.")
            return
        path = atlas_features.save_snapshot(self.inventory)
        self.snap_status.setText(f"Snapshot saved: {path}")

    def compare_snapshot(self):
        if not self.inventory.get("folders"):
            self.snap_status.setText("Wait for file analysis to finish before comparing.")
            return
        snaps = atlas_features.list_snapshots(self.inventory.get("root"))
        if not snaps:
            self.snap_status.setText("No snapshot saved yet for this drive. Use Save Snapshot first.")
            return
        with open(snaps[0], encoding="utf-8") as fh:
            old = json.load(fh)
        rows = atlas_features.diff_snapshots(old, self.inventory["folders"])
        self.snap_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            delta = row["delta"]
            change = ("+" if delta > 0 else "-") + format_bytes(abs(delta))
            vals = [row["path"], format_bytes(row["before"]), format_bytes(row["after"]), change]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if c == 3:
                    item.setForeground(QBrush(QColor("#F08A8A" if delta > 0 else "#7BE0B0")))
                self.snap_table.setItem(r, c, item)
        self.snap_status.setText(f"Compared with {os.path.basename(snaps[0])} ({old.get('scanned_at')}) · {len(rows)} changed folders")

    # ---------------- Export ----------------
    def export_report(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Report", os.path.join(os.path.expanduser("~"), "Documents", "SKNY-Storage-Atlas-Report.csv"),
                                              "CSV Report (*.csv);;JSON Report (*.json)")
        if not path:
            return
        try:
            atlas_features.export_report(path, self.inventory or {}, self.volumes, self.disk_info, self.layers_data)
            self.status.setText(f"Report exported: {path}")
        except OSError as exc:
            self.status.setText(f"Report could not be saved: {exc}")

    def closeEvent(self, event):
        for w in (self.scan_worker, self.detail_worker, self.inventory_worker):
            if w is not None and w.isRunning():
                if hasattr(w, "cancel"):
                    w.cancel.set()
                w.wait(3000)
        super().closeEvent(event)


class InventoryWorker(QThread):
    progress = Signal(str)
    done = Signal(dict)

    def __init__(self, root):
        super().__init__()
        self.root = root
        self.cancel = threading.Event()

    def run(self):
        try:
            data = atlas_features.scan_inventory(self.root, progress_cb=lambda m: self.progress.emit(m), cancel=self.cancel)
        except Exception:
            data = {}
        self.done.emit(data)


class DupWorker(QThread):
    progress = Signal(str)
    done = Signal(dict)

    def __init__(self, root):
        super().__init__()
        self.root = root
        self.cancel = threading.Event()

    def run(self):
        try:
            data = atlas_features.find_duplicates(self.root, progress_cb=lambda m: self.progress.emit(m), cancel=self.cancel)
        except Exception:
            data = {"root": self.root, "groups": [], "wasted": 0}
        self.done.emit(data)


class BloatWorker(QThread):
    progress = Signal(str)
    done = Signal(dict)

    def run(self):
        try:
            data = atlas_features.audit_bloat(progress_cb=lambda m: self.progress.emit(m))
        except Exception:
            data = {"rows": [], "reclaimable": 0}
        self.done.emit(data)


# --- 8. Application entry point ----------------------------------------------
def main():
    # Cyclic garbage collection running on a scanner thread can crash Qt painting
    # on this Python build. Collect cycles only on the GUI thread instead.
    gc.disable()
    app = QApplication(sys.argv)
    gc_timer = QTimer()
    gc_timer.setInterval(2000)
    gc_timer.timeout.connect(gc.collect)
    gc_timer.start()
    app._skny_gc_timer = gc_timer
    app.setApplicationName("SKNY LABS Storage Atlas")
    icon_file = asset_path("skny_labs.ico")
    if os.path.isfile(icon_file):
        app.setWindowIcon(QIcon(icon_file))
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET + TAB_STYLE)
    window = MainWindow()
    window.showMaximized()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
