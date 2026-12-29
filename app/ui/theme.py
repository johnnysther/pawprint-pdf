"""Colors, fonts, icons and common styles."""
import ctypes
import time
from ctypes import wintypes
from pathlib import Path

from functools import lru_cache

from PySide6.QtCore import QByteArray, QEventLoop, QLibraryInfo, QRectF, QSize, Qt, QTimer, QTranslator
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from shiboken6 import isValid

from .. import lang, library

ASSETS = Path(__file__).parents[1] / "assets"
LIGHT = dict(
    INK="#17191e", SUB="#5a5f69", FAINT="#a5a9b1", SURFACE="#ffffff", RAIL="#f6f6f7", HOVER="#efeff1", LINE="#e4e5e8", CANVAS="#ecedef",
    ACCENT="#1556d1", TINT="#e7e8eb", FILL="#1556d1", FILL_HOVER="#1047b0", ON_FILL="#ffffff", WARN="#b42318", BRAND="#1556d1", ON_BRAND="#ffffff",
    POP="#ffffff", POP_LINE="#cdd0d5", INVERSE="#17191e", ON_INVERSE="#ffffff", INVERSE_ACCENT="#a9caff", SCROLL="#c6c8cd", SCROLL_HOVER="#9a9ea6",
    FIELD="#ffffff", FIELD_LINE="#cfd2d7")
DARK = dict(
    INK="#eceef1", SUB="#a9adb5", FAINT="#6d717a", SURFACE="#212327", RAIL="#1b1d20", HOVER="#2f3237", LINE="#36393f", CANVAS="#121315",
    ACCENT="#8db9f7", TINT="#393c43", FILL="#3870c8", FILL_HOVER="#4a82d9", ON_FILL="#ffffff", WARN="#ff9d92", BRAND="#1a3f86", ON_BRAND="#ffffff",
    POP="#2b2e33", POP_LINE="#4a4e56", INVERSE="#eceef1", ON_INVERSE="#17191e", INVERSE_ACCENT="#1556d1", SCROLL="#4b4f57", SCROLL_HOVER="#696e78",
    FIELD="#17181b", FIELD_LINE="#464a52")
MARK = "#1556d1"   # marks drawn on the page. Paper is white even in dark mode, so this does not change
EDGE = "#cdd0d5"   # page border
NIGHT = "#1f2226"  # paper when documents are shown dark
SHUT = "#c42b1c"  # color when hovering the window close button. Same as Windows
DIM = 8, 13, 20, 158   # color covering everything except the uncovered spot in the tutorial (red, green, blue, strength)
MODES = {"system": "시스템 설정 사용", "light": "라이트 모드", "dark": "다크 모드"}
TONES = {"blue": ("파랑", ""), "sky": ("하늘색", "#5bc5ff"), "mint": ("민트", "#4fd1b5"), "green": ("초록", "#5cc26a"), "violet": ("보라", "#a78bfa"), "pink": ("분홍", "#ff8fb8"),
         "orange": ("주황", "#ffa24d"), "red": ("빨강", "#e5484d"), "gray": ("회색", "#8a99a6")}  # colors selectable as the accent color. Blue uses the ones set in LIGHT and DARK
dark, tone = False, ""  # tone is the accent color chosen by the user. Empty means blue
globals().update(LIGHT)


def _mix(a, b, k):
    """Mix b into color a by k."""
    x, y = QColor(a), QColor(b)
    return "#%02x%02x%02x" % tuple(round(p + (q - p) * k) for p, q in zip(x.getRgb()[:3], y.getRgb()[:3]))


def contrast(a, b):
    """Contrast between two colors. Text needs 4.5 or more to read well."""
    def light(c):
        return sum(k * (v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4) for k, v in zip((.2126, .7152, .0722), QColor(c).getRgbF()[:3]))
    x, y = sorted((light(a), light(b)))
    return (y + .05) / (x + .05)


def _until(c, to, ground, need=4.6):
    """Mix to into c until it reads well on ground."""
    return next((m for k in range(0, 101, 4) for m in [_mix(c, to, k / 100)] if contrast(m, ground) >= need), to)


def colors():
    """Color matching the current screen mode and accent color."""
    base = dict(DARK if dark else LIGHT)
    if not tone:
        return base | {"MARK": "#1556d1"}
    fill = _mix(tone, "#ffffff", .1) if dark else tone
    on = "#ffffff" if contrast("#ffffff", fill) >= 4.5 else "#05263a"
    if contrast(on, fill) < 4.5:  # make mid-brightness colors, on which neither white nor dark text reads well, a bit lighter
        fill = _until(fill, "#ffffff", on)
    tint = _mix(base["TINT"], tone, .05)
    brand = _mix(tone, "#000000", .45) if dark else fill  # the large surface of the start screen. Darkened in dark mode so it does not glare
    brand = _until(brand, "#000000", "#ffffff", 4.6 if dark else 1.7)  # the white button and the Yorang mascot must be visible
    if not dark and contrast(on, brand) < 4.5:
        brand = fill if on == "#ffffff" else _until(brand, "#ffffff", on)
    out = {"FILL": fill, "ON_FILL": on, "FILL_HOVER": _mix(fill, "#000000" if on == "#ffffff" else "#ffffff", .16), "TINT": tint, "BRAND": brand, "ON_BRAND": "#ffffff" if dark else on, "MARK": _until(tone, "#000000", "#ffffff", 3.6),
           "ACCENT": _until(tone, "#ffffff" if dark else "#000000", tint), "INVERSE_ACCENT": _until(tone, "#000000" if dark else "#ffffff", base["INVERSE"])}
    gray = {k: _mix("#%02x%02x%02x" % ((QColor(base[k]).lightness(),) * 3), tone, .05) for k in ("RAIL", "HOVER", "LINE", "CANVAS", "SCROLL", "SCROLL_HOVER", "POP_LINE", "FIELD_LINE")}  # tint the grays toward the chosen color
    return base | gray | out


def _qss():
    a, m, on = ASSETS.as_posix(), "dark" if dark else "light", "white" if ON_FILL == "#ffffff" else "dark"
    return f"""
* {{ font-family: '{lang.FACES[lang.now]}'; font-size: 13px; color: {INK}; }}
QMainWindow, QDialog, QMessageBox {{ background: {SURFACE}; }}
QToolTip {{ background: {INVERSE}; color: {ON_INVERSE}; border: 0; padding: 5px 8px; font-size: 12px; }}
QMenuBar {{ background: {SURFACE}; padding: 3px 8px; }}
QMenuBar::item {{ padding: 5px 10px; border-radius: 5px; background: transparent; }}
QMenuBar::item:selected {{ background: {HOVER}; }}
QMenu {{ background: {POP}; border: 1px solid {POP_LINE}; padding: 5px; }}
QMenu::item {{ padding: 6px 28px 6px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {TINT}; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 5px 8px; }}
QMenu::indicator {{ width: 14px; height: 14px; margin-left: 6px; }}
QMenu::indicator:checked {{ image: url({a}/tick_{m}.svg); }}
#bar {{ background: {SURFACE}; border-bottom: 1px solid {LINE}; }}
#bar QToolButton {{ border: 1px solid transparent; border-radius: 8px; padding: 4px 4px 4px; background: transparent; font-size: 12px; }}
#bar[tight="true"] QToolButton {{ padding: 4px 1px 4px; }}
#bar QToolButton:hover {{ background: {HOVER}; }}
#bar QToolButton:checked {{ background: transparent; color: {ACCENT}; font-weight: 600; }}
#bar QToolButton:disabled {{ color: {FAINT}; }}
#bar QToolButton[popupMode="1"], #bar[tight="true"] QToolButton[popupMode="1"] {{ padding-right: 22px; }}
#bar QToolButton::menu-button {{ border: none; border-left: 1px solid {LINE}; width: 17px; margin: 5px 0; }}
#bar QToolButton::menu-indicator {{ image: none; }}
#bar QLineEdit {{ padding: 3px 5px; }}
#side QToolButton {{ border: 1px solid transparent; border-radius: 6px; padding: 4px; background: transparent; }}
#side QToolButton:hover {{ background: {HOVER}; }}
#fold, #foldr {{ border: 0; border-radius: 0; padding: 0; background: {SURFACE}; }}
#fold {{ border-right: 1px solid {LINE}; }}
#foldr {{ border-left: 1px solid {LINE}; }}
#fold:hover, #foldr:hover {{ background: {HOVER}; }}
#tip {{ background: {POP}; border: 1px solid {POP_LINE}; border-radius: 6px; }}
#gap {{ background: {LINE}; }}
#side {{ background: {SURFACE}; }}
#rail, #formlist {{ background: {RAIL}; }}
#panel {{ background: {SURFACE}; }}
#home {{ background: {SURFACE}; }}
#sheet {{ background: {CANVAS}; }}
#sealbox {{ background: {FIELD}; border: 1px solid {FIELD_LINE}; }}
#dropline {{ background: {ACCENT}; border-radius: 1px; }}
QListWidget#thumbs, QListWidget#pages {{ border: 0; border-radius: 0; background: {SURFACE}; }}
QListWidget#pages {{ background: {CANVAS}; }}
QListWidget#thumbs::item {{ color: {SUB}; padding: 6px 0; border-radius: 6px; }}
QListWidget#thumbs::item:hover, QListWidget#thumbs::item:selected {{ background: transparent; }}
QListWidget#thumbs::item:selected {{ color: {ACCENT}; }}
QPushButton {{ background: {SURFACE}; border: 1px solid {FIELD_LINE}; border-radius: 6px; padding: 6px 13px; min-height: 18px; }}
QPushButton:hover {{ background: {HOVER}; }}
QPushButton:pressed {{ background: {LINE}; }}
QPushButton:focus, QToolButton:focus {{ border: 1px solid {ACCENT}; }}
QPushButton:disabled {{ color: {FAINT}; background: {RAIL}; border-color: {LINE}; }}
QPushButton:checked {{ background: {TINT}; border-color: {ACCENT}; color: {ACCENT}; }}
QPushButton#main {{ background: {FILL}; border-color: {FILL}; color: {ON_FILL}; font-weight: 600; }}
QPushButton#main:hover {{ background: {FILL_HOVER}; border-color: {FILL_HOVER}; }}
QPushButton#main:focus {{ border-color: {INK}; }}
QPushButton#main:disabled {{ background: {HOVER}; border-color: {HOVER}; color: {FAINT}; }}
QPushButton#plain, QPushButton#nav {{ border: 1px solid transparent; background: transparent; text-align: left; padding: 6px 8px; }}
QPushButton#nav {{ padding: 8px 10px; }}
QPushButton#link {{ border: 0; background: transparent; color: {ACCENT}; font-size: 12px; padding: 0 2px; min-height: 16px; }}
QPushButton#plain:hover, QPushButton#nav:hover {{ background: {HOVER}; }}
QPushButton#plain:focus, QPushButton#nav:focus {{ border-color: {ACCENT}; }}
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
  background: {FIELD}; border: 1px solid {FIELD_LINE}; border-radius: 6px; padding: 5px 8px; selection-background-color: {FILL}; selection-color: {ON_FILL}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QLineEdit[readOnly="true"], QPlainTextEdit[readOnly="true"] {{ background: {RAIL}; border-color: {LINE}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {FAINT}; background: {RAIL}; border-color: {LINE}; }}
QComboBox {{ padding-right: 20px; }}
QComboBox::drop-down {{ border: 0; width: 22px; }}
QComboBox::down-arrow {{ image: url({a}/down_{m}.svg); width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{ background: {POP}; border: 1px solid {POP_LINE}; outline: 0; selection-background-color: {TINT}; selection-color: {INK}; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {{ border: 0; width: 16px; background: transparent; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({a}/up_{m}.svg); width: 8px; height: 8px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({a}/down_{m}.svg); width: 8px; height: 8px; }}
QCheckBox, QRadioButton {{ spacing: 8px; padding: 2px 0; background: transparent; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {FAINT}; }}
QCheckBox::indicator, QListView::indicator, QTreeView::indicator, QTableView::indicator {{ width: 15px; height: 15px; border: 1px solid {SCROLL_HOVER}; border-radius: 4px; background: {FIELD}; }}
QCheckBox::indicator:hover {{ border-color: {ACCENT}; }}
QCheckBox::indicator:checked, QListView::indicator:checked, QTreeView::indicator:checked, QTableView::indicator:checked {{
  background: {FILL}; border-color: {FILL}; image: url({a}/check_{on}.svg); }}
QCheckBox::indicator:disabled {{ background: {RAIL}; border-color: {LINE}; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid {SCROLL_HOVER}; border-radius: 8px; background: {FIELD}; }}
QRadioButton::indicator:checked {{ background: {FILL}; border-color: {FILL}; image: url({a}/dot_{on}.svg); }}
#hits {{ background: {SURFACE}; border-bottom: 1px solid {LINE}; }}
QListView#hitlist {{ background: {SURFACE}; border: 0; outline: 0; }}
QListWidget, QTableWidget, QTreeWidget {{ background: {FIELD}; border: 1px solid {LINE}; border-radius: 6px; outline: 0; gridline-color: {LINE}; }}
#formlist QTreeWidget {{ background: transparent; selection-background-color: transparent; border: 0; border-radius: 0; show-decoration-selected: 0; }}
QTreeView::branch, QTreeView::branch:selected, QTreeView::branch:hover {{ background: transparent; border-image: none; }}
QSlider::groove:horizontal {{ height: 4px; border-radius: 2px; background: {FIELD_LINE}; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: {FILL}; }}
QSlider::handle:horizontal:hover {{ background: {FILL_HOVER}; }}
QListWidget::item, QTreeWidget::item {{ padding: 6px 8px; border-radius: 5px; }}
QListWidget#kinds {{ border: 0; background: transparent; font-size: 14px; font-weight: 600; }}
QListWidget#kinds::item {{ padding: 0 10px; border-radius: 6px; }}
QListWidget#kinds::item:hover {{ background: {HOVER}; }}
QListWidget#kinds::item:selected {{ background: {FILL}; color: {ON_FILL}; }}
QListWidget::item:hover, QTreeWidget::item:hover {{ background: {HOVER}; }}
QListWidget::item:selected, QTreeWidget::item:selected, QTableWidget::item:selected {{ background: {TINT}; color: {INK}; }}
QHeaderView, QTableCornerButton::section {{ background: {RAIL}; border: 0; }}
QHeaderView::section {{ background: {RAIL}; border: 0; border-bottom: 1px solid {LINE}; border-right: 1px solid {LINE}; padding: 5px; font-weight: 600; }}
QScrollArea {{ border: 0; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; border: 0; }}
QScrollBar:vertical {{ width: 11px; background: transparent; margin: 0; }}
QScrollBar:horizontal {{ height: 11px; background: transparent; margin: 0; }}
QScrollBar::handle {{ background: {SCROLL}; border-radius: 4px; margin: 2px; min-height: 30px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: {SCROLL_HOVER}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; border: 0; width: 0; height: 0; }}
QTabWidget::pane {{ border: 0; border-top: 1px solid {LINE}; }}
QTabBar::tab {{ padding: 8px 14px; border: 0; border-bottom: 2px solid transparent; color: {SUB}; background: transparent; }}
QTabBar::tab:selected {{ color: {INK}; border-bottom-color: {ACCENT}; font-weight: 600; }}
QProgressBar {{ border: 0; background: {HOVER}; height: 6px; border-radius: 3px; }}
QProgressBar::chunk {{ background: {FILL}; border-radius: 3px; }}
QSplitter::handle {{ background: {LINE}; }}
QLabel {{ background: transparent; }}
#brandside {{ background: {BRAND}; }}
#brandside QLabel#hello, #brandside QLabel#group, #brandside QLabel#sub {{ color: {ON_BRAND}; }}
#brandside QLabel#hello {{ font-size: 32px; font-weight: 700; }}
#brandside QLabel#group {{ font-size: 15px; font-weight: 700; }}
#brandside QPushButton#open {{ background: #ffffff; color: #17191e; border: 2px solid #ffffff; border-radius: 10px; font-size: 16px; font-weight: 700; min-height: 38px; }}
#brandside[small="true"] QLabel#hello {{ font-size: 17px; }}
#brandside QPushButton#open:hover {{ background: #eef1f6; }}
#brandside QPushButton#open:focus {{ border-color: #17191e; }}
#home QPushButton#act {{ border: 1px solid transparent; background: transparent; font-weight: 600; padding: 6px 7px; }}
#home QPushButton#act:hover {{ background: {HOVER}; }}
#home QPushButton#act:focus {{ border-color: {ACCENT}; }}
#home QLineEdit#seek {{ border: 1px solid {FIELD_LINE}; border-radius: 8px; font-size: 14px; padding: 5px 12px; }}
#home QLineEdit#seek:focus {{ border: 2px solid {ACCENT}; padding: 4px 11px; }}
QLabel#h0 {{ font-size: 24px; font-weight: 700; }}
QLabel#h1 {{ font-size: 20px; font-weight: 700; }}
QLabel#h2 {{ font-size: 14px; font-weight: 700; }}
QLabel#group {{ font-size: 13px; font-weight: 600; color: {SUB}; }}
QLabel#sub {{ color: {SUB}; font-size: 12px; }}
QLabel#fact {{ padding: 5px 10px; }}
QLabel#fact[odd="true"] {{ background: {TINT}; color: {ACCENT}; font-weight: 700; border-radius: 6px; padding: 5px 10px; }}
QLabel#warn {{ color: {WARN}; font-size: 12px; }}
#pop {{ background: {POP}; border: 1px solid {POP_LINE}; border-radius: 8px; }}
#toast {{ background: {INVERSE}; border-radius: 8px; }}
#toast QLabel {{ color: {ON_INVERSE}; }}
#toast QPushButton {{ background: transparent; border: 0; color: {INVERSE_ACCENT}; font-weight: 600; padding: 2px 6px; }}
#note {{ background: {INVERSE}; border: 0; border-radius: 9px; }}
#note QLabel {{ color: {ON_INVERSE}; }}
#note QPushButton, #note QPushButton#main {{ padding: 4px 10px; background: transparent; border: 1px solid transparent; color: {INVERSE_ACCENT}; font-weight: 700; }}
#note QPushButton:hover {{ color: {ON_INVERSE}; }}
#note QPushButton:focus, #note QToolButton:focus {{ border-color: {INVERSE_ACCENT}; }}
#note QToolButton {{ border: 1px solid transparent; border-radius: 6px; padding: 4px; background: transparent; }}
#picks {{ background: {INVERSE}; border: 0; border-radius: 6px; }}
#picks QToolButton {{ border: 0; border-radius: 4px; padding: 6px 9px; background: transparent; color: {ON_INVERSE}; }}
#picks QToolButton:hover {{ color: {INVERSE_ACCENT}; }}
"""


_P = {
    "shut": "M8 5.500l4.500 4.500L8 14.500", "open_": "M5.500 8l4.500 4.500L14.500 8",
    "seam": "M3 3.500h5.500v13H3M17 3.500h-5.500v13H17M10 7a3 3 0 010 6a3 3 0 010-6z", "shrink": "M5 3h7l3.500 3.500V17H5zM10 6.500v3.200M8.500 8.400L10 9.900l1.500-1.500M10 14.500v-3.200M8.500 12.700L10 11.200l1.500 1.500",
    "split": "M3 4h5v12H3zM12 4h5v5h-5zM12 11.500h5V16h-5z", "merge": "M4 3h6.500v5H4zM4 12h6.500v5H4zM13 5.500h3.500v9H13M15 12.800L13 14.500l2 1.700",
    "check": "M4 10.500l4 4L16 5.500", "one": "M5.500 3.500h9v13h-9z", "two": "M3 4h6v12H3zM11 4h6v12h-6z", "full": "M3 7.500V3.500h4.500M12.500 3.500H17v4M17 12.500v4h-4.500M7.500 16.500H3v-4",
    "laser": "M3.500 16.500l7-7M13.500 2.500v2.200M13.500 8.300v2.200M9.500 6.500h2.200M15.300 6.500h2.200M16.300 3.700l-1.500 1.500M10.700 3.700l1.500 1.500M16.300 9.300l-1.500-1.500",
    "black": "M3 4h14v10H3zM7.500 17h5M4 13L16 5",
    "open": "M3 6.5h5l1.6 2H17v8H3z", "new": "M5 3h7l3.5 3.5V17H5zM12 3v3.5h3.5M10 9.5v4.5M7.7 11.7h4.6",
    "save": "M4 4h9.5L16 6.5V16H4zM7 4v4h5.5V4M7 16v-4.5h6V16", "print": "M6 8V3.5h8V8M6 14H3.5V8h13v6H14M6 11.5h8v5H6z",
    "select": "M5 3l10.5 7-4.6 1 2.6 5-1.9 1-2.6-5L5.6 15z", "text": "M4.5 6V4h11v2M10 4v12M7.8 16h4.4", "body": "M3 5h14M3 9h7M3 13h5M10.5 16.500l.7-2.700 4.600-4.600 2 2-4.600 4.600z",
    "image": "M3 4.5h14v11H3zM3 13l4-4 3.5 3.5L13 10l4 3.5M12.7 7.3h.1", "pen": "M4 16l1-4 8.6-8.6 3 3L8 15zM11.6 5.4l3 3",
    "marker": "M6 11l6.5-7L16 7.500 9.500 14zM6 11l-1 4 4.500-1M4 17h12", "mask": "M3 5h14v10H3zM3.500 14.500L12 5.500M8 14.500L16.500 6",
    "mosaic": "M3 3h14v14H3zM3 7.700h14M3 12.300h14M7.700 3v14M12.300 3v14M4 5.300h2.700M8.700 10h2.600M13.300 14.700H16M13.300 5.300H16M4 14.700h2.700", "snip": "M3 7V3.500h4M13 3.500h4V7M17 13v3.500h-4M7 16.500H3V13M7 7.500h6v5H7z", "erase": "M8.500 16H17M11.500 4l4.500 4.500L9 15.500H6.500L3 12zM7.300 8.200l4.500 4.500",
    "blank": "M3 6V4.500h2M8.500 4.500h3M15 4.500h2V6M17 9v2M17 14v1.500h-2M11.500 15.500h-3M5 15.500H3V14M3 11V9",
    "left": "M12 5.500L7.500 10l4.500 4.500", "right": "M8 5.500l4.500 4.500L8 14.500",
    "trash": "M4 6h12M8 6V4h4v2M5.500 6l.8 10.500h7.400L14.500 6M8.500 9v5M11.500 9v5",
    "turn_r": "M15.500 10a5.500 5.500 0 11-1.600-3.900M14.500 3v3.500H11", "turn_l": "M4.500 10a5.500 5.500 0 101.600-3.900M5.500 3v3.500H9",
    "extract": "M9 3.500H4v13h9V11M11 3.500h5.500V9M16 4L9.500 10.500",
    "drop": "M11 5.500l3.500 3.500M12.200 6.700l2-2a1.800 1.800 0 012.600 2.600l-2 2M11.700 6.200L5 13v2h2l6.800-6.700M5 15l-1.500 1.500",
    "copy": "M7 7h9v10H7zM4 13V3.500h8.500", "flow": "M3 5h14M3 10h14M3 15h6M12.500 12.500L10 15l2.500 2.500M10 15h7v-5", "under": "M6 4v5.500a4 4 0 008 0V4M5 16.500h10", "strike": "M13.500 6.200C13 4.900 11.700 4 10 4c-2 0-3.500 1-3.500 2.600 0 1.500 1.200 2.200 3.500 2.900M4 10.500h12M6.500 13c.4 1.900 1.800 3 3.600 3 2.200 0 3.700-1.100 3.700-2.900",
    "undo": "M7 5L3.500 8.500 7 12M3.500 8.500H12a4 4 0 010 8H8", "redo": "M13 5l3.500 3.500L13 12M16.500 8.500H8a4 4 0 000 8h4",
    "minus": "M5 10h10", "plus": "M5 10h10M10 5v10", "find": "M9 14A5 5 0 109 4a5 5 0 000 10zM12.700 12.700L17 17",
    "fill": "M4 4h12v12H4zM7 8h6M7 12h4", "tour": "M10 3a7 7 0 100 14a7 7 0 000-14zM8.500 7.300v5.400L12.700 10z", "up": "M5 12l5-5 5 5", "down": "M5 8l5 5 5-5", "x": "M5 5l10 10M15 5L5 15",
}
ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<path d="M12 3h40a7 7 0 017 7v36L46 61H12a7 7 0 01-7-7V10a7 7 0 017-7z" fill="#3f7be0"/><path d="M59 46H50a4 4 0 00-4 4v11z" fill="#b9d3fb"/>
<circle cx="17.500" cy="19" r="7.500" fill="#ffffff"/><circle cx="46.500" cy="19" r="7.500" fill="#ffffff"/>
<circle cx="18" cy="19.500" r="3.800" fill="#f7bfc6"/><circle cx="46" cy="19.500" r="3.800" fill="#f7bfc6"/>
<path d="M32 14c12.500 0 20 8.500 20 19 0 10.500-8.500 17.500-20 17.500S12 43.500 12 33c0-10.500 7.500-19 20-19z" fill="#ffffff"/>
<ellipse cx="32" cy="39.500" rx="9.800" ry="7.600" fill="#e3edf9"/>
<circle cx="22.300" cy="30.500" r="2.900" fill="#1d2838"/><circle cx="41.700" cy="30.500" r="2.900" fill="#1d2838"/>
<circle cx="23.300" cy="29.500" r=".95" fill="#ffffff"/><circle cx="42.700" cy="29.500" r=".95" fill="#ffffff"/>
<ellipse cx="17.800" cy="37" rx="3" ry="2" fill="#fbd0d5"/><ellipse cx="46.200" cy="37" rx="3" ry="2" fill="#fbd0d5"/>
<path d="M28 35.500c0-1.600 1.800-2.300 4-2.300s4 .7 4 2.300c0 1.900-2.400 3.700-4 3.700s-4-1.800-4-3.700z" fill="#1d2838"/>
<path d="M32 39v2.200M32 41.200c-.9 2.300-4 2.300-5 .3M32 41.200c.9 2.300 4 2.300 5 .3" stroke="#1d2838" stroke-width="1.500" fill="none" stroke-linecap="round"/>
</svg>"""

BEAR = ICON[ICON.index('<circle cx="17.500"'):ICON.index("</svg>")]  # just the face, without the document

HAND = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
<path d="M12.500 3.500a2.300 2.300 0 014.600 0V13l1.200.2c.5-.9 2.700-.8 3.100.5.8-.6 2.700-.3 3 1 1-.4 2.600.2 2.600 1.900v5.200c0 4.200-2.600 7.200-6.900 7.200h-2.600c-2.700 0-4.300-1-5.700-3L6 18.700c-1.600-2.300 1.100-4.300 2.900-2.700l3.600 3.200z"
 fill="#ffffff" stroke="#17212b" stroke-width="1.700" stroke-linejoin="round"/><path d="M18.300 13.500v5M21.400 14v4.500M24.400 15v3.700" stroke="#17212b" stroke-width="1.300" fill="none" stroke-linecap="round"/>
</svg>"""


def pixmap(svg, size, dpr=2):
    return QPixmap(_drawn(svg, size, dpr))


@lru_cache(400)
def _drawn(svg, size, dpr):
    """An icon drawn once is reused. Redrawing button icons every time a panel opens makes the screen change late."""
    pm = QPixmap(QSize(size, size) * dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, size * dpr, size * dpr))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def plate(name):
    """Icon for a toggle tool on the toolbar. When on, a white picture shows inside a blue rectangle."""
    def one(c, back=""):
        return pixmap(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 30 30">{back}<g transform="translate(5 5)"><path d="{_P[name]}" fill="none" stroke="{c}" '
                      'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></g></svg>', 30)
    i = QIcon(one(INK))
    for m in (QIcon.Normal, QIcon.Active, QIcon.Selected):
        i.addPixmap(one(ON_FILL, f'<rect x="1" y="2" width="28" height="26" rx="7" fill="{FILL}"/>'), m, QIcon.On)
    i.addPixmap(one(FAINT), QIcon.Disabled)
    return i


def icon(name, color=None, size=20):
    def one(c):
        return pixmap(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><path d="{_P[name]}" fill="none" stroke="{c}" '
                      'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>', size)
    i = QIcon(one(color or INK))
    i.addPixmap(one(ACCENT), QIcon.Normal, QIcon.On)
    i.addPixmap(one(FAINT), QIcon.Disabled)
    return i


def put_icon(button, name):
    """Set an icon. When the screen mode changes, refresh redraws it under the same name."""
    button.setProperty("ic", name)
    if button.property("plate"):
        return button.setIcon(plate(name))
    over = {"main": ON_FILL, "open": LIGHT["INK"], "onnote": ON_INVERSE}.get(button.objectName())
    button.setIcon(icon(name, over))


def app_icon():
    i = QIcon()
    for s in (16, 24, 32, 48, 64, 256):
        i.addPixmap(pixmap(ICON, s, 1))
    return i


def room(win):
    """Largest window size that fits on the screen, less the room taken by the title bar and borders."""
    area = win.screen().availableGeometry()
    return QSize(area.width() - 16, area.height() - 40)


def fit(win, width, height):
    """Set the window size. On a small screen, shrink it so the title bar and bottom buttons stay on screen."""
    win.resize(QSize(width, height).boundedTo(room(win)))


def inside(win):
    """Move a window that has gone off screen back onto it."""
    area, r = win.screen().availableGeometry(), win.frameGeometry()
    win.move(max(area.left(), min(r.left(), area.right() - r.width() + 1)), max(area.top(), min(r.top(), area.bottom() - r.height() + 1)))


def _palette(app):
    pal, R, G = app.style().standardPalette(), QPalette.ColorRole, QPalette.ColorGroup
    for r, c in ((R.Window, SURFACE), (R.WindowText, INK), (R.Base, FIELD), (R.AlternateBase, RAIL), (R.Text, INK), (R.Button, SURFACE),
                 (R.ButtonText, INK), (R.BrightText, WARN), (R.Highlight, FILL), (R.HighlightedText, ON_FILL), (R.ToolTipBase, INVERSE),
                 (R.ToolTipText, ON_INVERSE), (R.Link, ACCENT), (R.LinkVisited, ACCENT), (R.PlaceholderText, SCROLL_HOVER), (R.Light, SURFACE),
                 (R.Midlight, LINE), (R.Mid, LINE), (R.Dark, POP_LINE), (R.Shadow, CANVAS)):
        pal.setColor(r, QColor(c))
    for r in (R.WindowText, R.Text, R.ButtonText):
        pal.setColor(G.Disabled, r, QColor(FAINT))
    return pal


def caption(win):
    """Paint the window title bar the same color as what is just below so they look like one surface. Windows 10 lacks this, so it is left as is."""
    if not win.isWindow() or QGuiApplication.platformName() != "windows":
        return
    for what, c in ((35, SURFACE), (36, INK)):  # DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR
        v = ctypes.c_int(int(c[5:7] + c[3:5] + c[1:3], 16))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(win.winId())), what, ctypes.byref(v), 4)


def _take_size(win):
    """Wait for the size of a maximized window to arrive, up to 0.3 s. Laid out at the earlier size, the panes overlap in the first picture."""
    r, end = wintypes.RECT(), time.monotonic() + .3
    ctypes.windll.user32.GetClientRect(ctypes.c_void_p(int(win.winId())), ctypes.byref(r))
    want = r.right / win.devicePixelRatioF()
    while isValid(win) and win.isVisible() and abs(win.width() - want) > 1 and time.monotonic() < end:
        QGuiApplication.processEvents(QEventLoop.ExcludeUserInputEvents | QEventLoop.ExcludeSocketNotifiers, 5)


def show(win):
    """Show the program window only once it is laid out at its real size and painted. A maximized window otherwise appears white, then half laid out. The Windows opening
    effect is skipped too, because it draws the window shrunk and the text looks smeared. The effect is back right after, for minimizing and maximizing."""
    if QGuiApplication.platformName() != "windows":
        return win.show()

    def put(what, on):
        if isValid(win):
            v = ctypes.c_int(on)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(win.winId())), what, ctypes.byref(v), 4)
    still, cloak = 3, 13  # DWMWA_TRANSITIONS_FORCEDISABLED, DWMWA_CLOAK
    put(still, True)
    put(cloak, True)
    try:
        win.show()
        if win.isMaximized():  # Windows has made it large already, but the new size reaches the window as an event of its own
            _take_size(win)
        for _ in range(3):  # one layout can call for another
            QGuiApplication.sendPostedEvents()  # only laying out and painting. Timers wait, so no other window can come up in the meantime
        if isValid(win):
            win.repaint()
    finally:
        put(cloak, False)
    QTimer.singleShot(600, lambda: put(still, False))


def apply(app, mode="system", color=None):
    """Change the screen mode and accent color. mode is system, light or dark and color is a color value. Empty string means blue, None the current color. Open
    windows change at once."""
    global dark, tone
    tone = tone if color is None else color if QColor(color).isValid() else ""
    hints, S = app.styleHints(), Qt.ColorScheme
    hints.setColorScheme({"light": S.Light, "dark": S.Dark}.get(mode, S.Unknown))  # the window title bar changes too
    dark = mode == "dark" or mode == "system" and hints.colorScheme() == S.Dark
    globals().update(colors())
    app.setPalette(_palette(app))
    app.setStyleSheet(_qss())
    for w in app.allWidgets():
        if isValid(w) and w.property("ic"):
            put_icon(w, w.property("ic"))
    for w in app.topLevelWidgets():
        if isValid(w) and w.isVisible():
            caption(w)
    for w in app.allWidgets():  # retheme can delete other widgets, so handle only those still there
        if isValid(w) and hasattr(w, "retheme"):
            w.retheme()
        if isValid(w):
            w.update()


def setup(app):
    from .widgets import tidy_here
    tidy_here(app)
    kept = library.Settings()
    lang.pick(kept.get("lang", ""))
    lang.unit = kept.get("unit", "")
    qt = QTranslator(app)  # show the input box right-click menu and the 'OK' and 'Cancel' buttons in the program's language
    if lang.now in lang.QT and qt.load(lang.QT[lang.now], QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(qt)
    for f in (ASSETS / "fonts").glob("*.otf"):
        QFontDatabase.addApplicationFont(str(f))
    f = QFont(lang.FACES[lang.now])
    f.setPixelSize(13)
    f.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(f)
    app.setStyle("Fusion")
    app.setWindowIcon(app_icon())
    apply(app, "light")
