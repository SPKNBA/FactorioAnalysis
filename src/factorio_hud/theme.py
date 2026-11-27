"""Factorio-styled QSS palette."""

BG = "#1b1a17"          # near-black warm
BG_PANEL = "#2a2823"    # panels
BG_RAISED = "#363228"
BORDER = "#5a5243"
TEXT = "#f4e5c1"        # creamy
TEXT_DIM = "#c4b48a"
ACCENT = "#ffb01f"      # Factorio orange
ACCENT_HI = "#ffd37a"
DANGER = "#d14e2a"
OK = "#8bc34a"

STYLE = f"""
QWidget#root {{
    background: {BG};
    border: 1px solid {BORDER};
    border-radius: 6px;
}}
QWidget {{
    color: {TEXT};
    font-family: "Helvetica Neue", "Arial", sans-serif;
    font-size: 13px;
}}
QWidget#titlebar {{
    background: #241f16;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    border-bottom: 1px solid {BORDER};
}}
QLabel#title {{
    color: {ACCENT};
    font-weight: 700;
    letter-spacing: 1px;
    padding-left: 10px;
    padding-top: 4px;
    padding-bottom: 4px;
}}
QPushButton {{
    background: {BG_RAISED};
    color: {TEXT};
    border: 1px solid {BORDER};
    border-radius: 4px;
    padding: 5px 10px;
}}
QPushButton:hover {{
    background: #45402e;
    border: 1px solid {ACCENT};
}}
QPushButton:pressed {{
    background: #222018;
}}
QPushButton#accent {{
    background: {ACCENT};
    color: #1b1a17;
    font-weight: 700;
    border: 1px solid {ACCENT_HI};
}}
QPushButton#accent:hover {{
    background: {ACCENT_HI};
}}
QPushButton#chrome {{
    background: transparent;
    border: none;
    padding: 2px 8px;
    color: {TEXT_DIM};
    font-weight: 700;
}}
QPushButton#chrome:hover {{
    color: {ACCENT};
}}
QLineEdit, QDoubleSpinBox, QComboBox {{
    background: {BG_PANEL};
    border: 1px solid {BORDER};
    border-radius: 4px;
    padding: 4px 6px;
    color: {TEXT};
    selection-background-color: {ACCENT};
    selection-color: {BG};
}}
QLineEdit:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1px solid {ACCENT};
}}
QComboBox QAbstractItemView {{
    background: {BG_PANEL};
    border: 1px solid {BORDER};
    selection-background-color: {ACCENT};
    selection-color: {BG};
    color: {TEXT};
}}
QTreeWidget, QListWidget {{
    background: {BG_PANEL};
    alternate-background-color: #2f2b22;
    border: 1px solid {BORDER};
    border-radius: 4px;
    selection-background-color: {ACCENT};
    selection-color: {BG};
}}
QHeaderView::section {{
    background: #322d21;
    color: {TEXT_DIM};
    border: 0;
    border-bottom: 1px solid {BORDER};
    padding: 4px 6px;
    font-weight: 700;
}}
QLabel#section {{
    color: {ACCENT};
    font-weight: 700;
    padding-top: 2px;
    padding-bottom: 2px;
    letter-spacing: 0.5px;
}}
QLabel#dim {{
    color: {TEXT_DIM};
}}
QScrollBar:vertical {{
    background: {BG};
    width: 10px;
}}
QScrollBar::handle:vertical {{
    background: {BG_RAISED};
    border-radius: 4px;
    min-height: 30px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QFrame#divider {{
    background: {BORDER};
    max-height: 1px;
    min-height: 1px;
}}
"""
