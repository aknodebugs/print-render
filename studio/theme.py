"""Aussehen von print-render Studio: Farben, Stylesheet, Logo."""
from __future__ import annotations
_HERE = __import__("pathlib").Path(__file__).resolve().parent.as_posix()

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPalette, QPixmap)
from PySide6.QtWidgets import QApplication

BG = "#0E0F12"
SURFACE = "#15171B"
CARD = "#1A1C21"
CARD_HI = "#20232A"
BORDER = "#262930"
TEXT = "#ECECF1"
MUTED = "#8B909C"
ACCENT = "#8B5CF6"
ACCENT2 = "#EC4899"
OK = "#4ADE80"
WARN = "#F5B94A"
BAD = "#F87171"
INFO = "#60A5FA"

STATE_COLOURS = {"läuft": OK, "pausiert": WARN, "fertig": MUTED, "fehler": BAD, "abgebrochen": "#6B7280", "übersprungen": "#565A63",
                 "wartend": INFO}


def font(size=10, weight=QFont.Normal) -> QFont:
    f = QFont("Segoe UI Variable Text", size)
    f.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Arial"])
    f.setWeight(weight)
    return f


def logo_pixmap(size=64) -> QPixmap:
    """Gestapelte Druckschichten mit Farbverlauf (Violett -> Pink), die obere Schicht leicht versetzt."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = size / 64.0
    g = QLinearGradient(0, 0, size, size)
    g.setColorAt(0, QColor(ACCENT))
    g.setColorAt(1, QColor(ACCENT2))
    bg = QPainterPath()
    bg.addRoundedRect(QRectF(2 * s, 2 * s, 60 * s, 60 * s), 15 * s, 15 * s)
    p.fillPath(bg, QColor("#17181D"))
    p.setPen(QColor(BORDER))
    p.drawPath(bg)
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    for i in range(5):
        off = (2 - i) * 1.2 * s * (1 if i % 2 else -1) * 0.5
        p.drawRoundedRect(QRectF((13 + off) * s, (14 + i * 8.6) * s, 38 * s, 6.2 * s), 3.1 * s, 3.1 * s)
    p.end()
    return pm


def app_icon() -> QIcon:
    ic = QIcon()
    for sz in (16, 24, 32, 48, 64, 128, 256):
        ic.addPixmap(logo_pixmap(sz))
    return ic


def apply(app: QApplication):
    app.setStyle("Fusion")
    app.setFont(font(10))
    pal = QPalette()
    for role, col in {
        QPalette.Window: BG, QPalette.WindowText: TEXT, QPalette.Base: SURFACE, QPalette.AlternateBase: CARD,
        QPalette.ToolTipBase: CARD_HI, QPalette.ToolTipText: TEXT, QPalette.Text: TEXT, QPalette.Button: CARD,
        QPalette.ButtonText: TEXT, QPalette.BrightText: BAD, QPalette.Highlight: ACCENT,
        QPalette.HighlightedText: "#FFFFFF", QPalette.Link: "#B79CFF", QPalette.PlaceholderText: MUTED,
    }.items():
        pal.setColor(role, QColor(col))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        pal.setColor(QPalette.Disabled, role, QColor("#5C606B"))
    app.setPalette(pal)
    app.setStyleSheet(f"""
    QMainWindow, QDialog {{ background: {BG}; }}
    QWidget {{ color: {TEXT}; }}
    QToolTip {{ color: {TEXT}; background: {CARD_HI}; border: 1px solid {BORDER}; padding: 4px 6px; border-radius: 6px; }}

    #sidebar {{ background: {SURFACE}; border-right: 1px solid {BORDER}; }}
    #brand {{ font-size: 15px; font-weight: 700; }}
    #brandsub {{ color: {MUTED}; font-size: 11px; }}
    QPushButton#nav {{ text-align: left; padding: 10px 14px; border: 0; border-radius: 10px; color: {MUTED};
                       background: transparent; font-size: 13px; }}
    QPushButton#nav:hover {{ background: {CARD}; color: {TEXT}; }}
    QPushButton#nav:checked {{ background: {CARD_HI}; color: #FFFFFF; font-weight: 600; }}

    #pagetitle {{ font-size: 24px; font-weight: 700; }}
    #pagesub {{ color: {MUTED}; font-size: 12px; }}
    #card {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 14px; }}
    #cardtitle {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
    #big {{ font-size: 26px; font-weight: 700; }}
    #muted {{ color: {MUTED}; }}
    #chip {{ background: {CARD_HI}; border-radius: 10px; padding: 2px 10px; color: {MUTED}; font-size: 11px; }}

    QGroupBox {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 14px; margin-top: 18px;
                 padding: 16px 12px 10px 12px; font-weight: 600; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 16px; padding: 0 6px; color: #C4B5FD; }}

    QPushButton {{ padding: 8px 16px; border: 1px solid {BORDER}; border-radius: 10px; background: {CARD_HI};
                   color: {TEXT}; }}
    QPushButton:hover {{ background: #292C35; border-color: #343845; }}
    QPushButton:pressed {{ background: {ACCENT}; border-color: {ACCENT}; }}
    QPushButton#seg:checked {{ background: {ACCENT}; border-color: {ACCENT}; color: white; font-weight: 600; }}
    QPushButton#tool {{ padding: 6px 4px; font-size: 15px; }}
    QPushButton:disabled {{ color: #5C606B; background: {CARD}; }}
    QPushButton#primary {{ border: 0; color: white; font-weight: 600;
        background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {ACCENT}, stop:1 {ACCENT2}); }}
    QPushButton#primary:hover {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #9B73F8, stop:1 #F062AB); }}

    QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTimeEdit, QPlainTextEdit, QListWidget {{
        background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 9px; padding: 6px 8px;
        selection-background-color: {ACCENT}; }}
    QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QTimeEdit:focus {{ border-color: {ACCENT}; }}
    QComboBox::drop-down {{ border: 0; width: 26px; }}
    QComboBox::down-arrow {{ image: url({_HERE}/arrow_down.png); width: 10px; height: 6px; margin-right: 10px; }}
    QComboBox::down-arrow:disabled {{ image: url({_HERE}/arrow_down_off.png); }}
    QComboBox QAbstractItemView {{ background: {CARD}; border: 1px solid {BORDER}; selection-background-color: {ACCENT}; }}
    QCheckBox, QRadioButton {{ spacing: 8px; }}
    QCheckBox::indicator, QRadioButton::indicator {{ width: 18px; height: 18px; }}
    QCheckBox::indicator {{ border: 1px solid #3A3E49; border-radius: 5px; background: {SURFACE}; }}
    QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; image: none; }}
    QRadioButton::indicator {{ border: 1px solid #3A3E49; border-radius: 9px; background: {SURFACE}; }}
    QRadioButton::indicator:checked {{ background: qradialgradient(cx:0.5,cy:0.5,radius:0.5,fx:0.5,fy:0.5,stop:0 #FFFFFF,stop:0.35 #FFFFFF,stop:0.4 {ACCENT},stop:1 {ACCENT}); border: 1px solid {ACCENT}; }}

    QTableWidget {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 14px; gridline-color: transparent;
                    alternate-background-color: {CARD}; }}
    QTableWidget::item {{ padding: 6px 8px; border-bottom: 1px solid {BORDER}; }}
    QTableWidget::item:selected {{ background: #2A2540; color: white; }}
    QHeaderView::section {{ background: {CARD}; color: {MUTED}; padding: 8px; border: 0;
                            border-bottom: 1px solid {BORDER}; font-weight: 600; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: #333743; border-radius: 4px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: #454A59; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: #333743; border-radius: 4px; min-width: 30px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollArea {{ border: 0; background: transparent; }}
    QProgressBar {{ background: {SURFACE}; border: 0; border-radius: 5px; height: 10px; text-align: center; color: transparent; }}
    QProgressBar::chunk {{ border-radius: 5px;
        background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {ACCENT}, stop:1 {ACCENT2}); }}
    QStatusBar {{ background: {SURFACE}; color: {MUTED}; border-top: 1px solid {BORDER}; }}
    QMenu {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 10px; padding: 6px; }}
    QMenu::item {{ padding: 7px 18px; border-radius: 6px; }}
    QMenu::item:selected {{ background: {ACCENT}; }}
    """)
