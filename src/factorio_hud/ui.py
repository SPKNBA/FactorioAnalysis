"""The HUD window itself."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt6 import QtCore, QtGui, QtWidgets

from . import launcher, theme
from .bridge import Bridge, EntityContext
from .db import DB, Recipe, Machine
from .engine import Engine, Node, Solution

RATE_UNITS = {"/s": 1.0, "/min": 1.0 / 60.0}


def fmt_rate(rate: float, unit_label: str) -> str:
    v = rate / RATE_UNITS[unit_label] if unit_label == "/min" else rate
    if v == 0:
        return f"0 {unit_label}"
    if v < 0.01:
        return f"{v:.4f} {unit_label}"
    if v < 1:
        return f"{v:.3f} {unit_label}"
    if v < 100:
        return f"{v:.2f} {unit_label}"
    return f"{v:,.1f} {unit_label}"


def fmt_count(n: float) -> str:
    if n == 0:
        return "0"
    if n < 10:
        return f"{n:.2f}"
    return f"{n:,.1f}"


class SearchableCombo(QtWidgets.QComboBox):
    """Combo box with built-in fuzzy-prefix autocomplete."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
        self.setMaxVisibleItems(16)
        completer = self.completer()
        completer.setFilterMode(QtCore.Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(QtCore.Qt.CaseSensitivity.CaseInsensitive)

    def currentKey(self) -> str | None:
        """Internal name of the selected product (e.g. 'iron-plate')."""
        idx = self.currentIndex()
        if idx < 0:
            return None
        return self.itemData(idx)


class TitleBar(QtWidgets.QWidget):
    """Draggable custom title bar with chrome buttons."""

    def __init__(self, window: "HudWindow"):
        super().__init__(window)
        self._window = window
        self.setObjectName("titlebar")
        self.setFixedHeight(32)
        self._drag_offset: QtCore.QPoint | None = None

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(0)

        title = QtWidgets.QLabel("▣ FACTORIO HUD")
        title.setObjectName("title")
        lay.addWidget(title)
        lay.addStretch(1)

        self.settings_btn = QtWidgets.QPushButton("⚙")
        self.settings_btn.setObjectName("chrome")
        self.settings_btn.setToolTip("Settings")
        self.settings_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.settings_btn)

        self.follow_btn = QtWidgets.QPushButton("LINK")
        self.follow_btn.setObjectName("chrome")
        self.follow_btn.setCheckable(True)
        self.follow_btn.setChecked(True)
        self.follow_btn.setToolTip("Follow in-game focus (via factorio-hud-bridge mod)")
        self.follow_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.follow_btn)

        self.pin_btn = QtWidgets.QPushButton("⇡")
        self.pin_btn.setObjectName("chrome")
        self.pin_btn.setToolTip("Always on top (on)")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(True)
        self.pin_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.pin_btn)

        min_btn = QtWidgets.QPushButton("–")
        min_btn.setObjectName("chrome")
        min_btn.setToolTip("Minimize")
        min_btn.clicked.connect(window.showMinimized)
        min_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        lay.addWidget(min_btn)

        close_btn = QtWidgets.QPushButton("✕")
        close_btn.setObjectName("chrome")
        close_btn.setToolTip("Close")
        close_btn.clicked.connect(window.close)
        close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        lay.addWidget(close_btn)

    def mousePressEvent(self, e: QtGui.QMouseEvent):
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self._drag_offset = e.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e: QtGui.QMouseEvent):
        if self._drag_offset is not None and e.buttons() & QtCore.Qt.MouseButton.LeftButton:
            self._window.move(e.globalPosition().toPoint() - self._drag_offset)
            e.accept()

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent):
        self._drag_offset = None
        e.accept()


class SettingsPanel(QtWidgets.QWidget):
    """Collapsible panel for per-category machine selection."""

    changed = QtCore.pyqtSignal()

    def __init__(self, db: DB, parent=None):
        super().__init__(parent)
        self.db = db
        self._combos: dict[str, QtWidgets.QComboBox] = {}

        lay = QtWidgets.QFormLayout(self)
        lay.setContentsMargins(10, 6, 10, 10)
        lay.setHorizontalSpacing(10)
        lay.setVerticalSpacing(6)
        lay.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        header = QtWidgets.QLabel("MACHINE PER CATEGORY")
        header.setObjectName("section")
        lay.addRow(header)

        for cat in sorted(db.category_to_machines.keys()):
            machines = db.category_to_machines[cat]
            if len(machines) <= 1:
                continue      # no choice to make
            combo = QtWidgets.QComboBox()
            for mname in machines:
                m = db.machines[mname]
                combo.addItem(f"{db.display_name(mname)}  (×{m.speed:g})", mname)
            combo.currentIndexChanged.connect(lambda _i: self.changed.emit())
            self._combos[cat] = combo
            label = QtWidgets.QLabel(cat.replace("-", " ").title())
            lay.addRow(label, combo)

        divider = QtWidgets.QFrame()
        divider.setObjectName("divider")
        lay.addRow(divider)

        drill_header = QtWidgets.QLabel("DRILL PER RESOURCE CATEGORY")
        drill_header.setObjectName("section")
        lay.addRow(drill_header)
        self._drill_combos: dict[str, QtWidgets.QComboBox] = {}
        for cat in sorted(db.category_to_drills.keys()):
            drills = db.category_to_drills[cat]
            if len(drills) <= 1:
                continue
            combo = QtWidgets.QComboBox()
            for dname in drills:
                dr = db.drills[dname]
                combo.addItem(f"{db.display_name(dname)}  (×{dr.speed:g})", dname)
            combo.currentIndexChanged.connect(lambda _i: self.changed.emit())
            self._drill_combos[cat] = combo
            lay.addRow(QtWidgets.QLabel(cat.replace("-", " ").title()), combo)

    def machine_for_category(self) -> dict[str, str]:
        return {cat: c.currentData() for cat, c in self._combos.items() if c.currentData()}

    def drill_for_category(self) -> dict[str, str]:
        return {cat: c.currentData() for cat, c in self._drill_combos.items() if c.currentData()}


class ProductionTree(QtWidgets.QTreeWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderLabels(["Item", "Rate", "Machine", "Count"])
        self.setAlternatingRowColors(True)
        self.setRootIsDecorated(True)
        self.setUniformRowHeights(True)
        self.setColumnWidth(0, 230)
        self.setColumnWidth(1, 90)
        self.setColumnWidth(2, 140)
        self.setColumnWidth(3, 60)
        header = self.header()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(True)

    def populate(self, node: Node, db: DB, unit_label: str):
        self.clear()
        root = self._build(node, db, unit_label)
        self.addTopLevelItem(root)
        self.expandAll()

    def _build(self, node: Node, db: DB, unit_label: str) -> QtWidgets.QTreeWidgetItem:
        item = QtWidgets.QTreeWidgetItem()
        name = db.display_name(node.product)
        item.setText(0, name)
        item.setText(1, fmt_rate(node.rate, unit_label))

        if node.kind == "craft" and node.recipe and node.machine:
            item.setText(2, db.display_name(node.machine.name))
            item.setText(3, fmt_count(node.machines_needed))
            if node.recipe.name != node.product:
                item.setToolTip(0, f"via recipe: {node.recipe.name}")
        elif node.kind == "mine" and node.drill:
            extra = ""
            if node.fluid_input:
                fname, frate = node.fluid_input
                extra = f"  +{db.display_name(fname)} {fmt_rate(frate, unit_label)}"
            item.setText(2, db.display_name(node.drill.name) + extra)
            item.setText(3, fmt_count(node.drills_needed))
        else:
            item.setText(2, "raw input")
            if node.note:
                item.setToolTip(0, node.note)

        # Byproducts shown as muted children
        for bp_name, bp_rate in node.byproducts:
            bp = QtWidgets.QTreeWidgetItem()
            bp.setText(0, f"↳ byproduct: {db.display_name(bp_name)}")
            bp.setText(1, "+" + fmt_rate(bp_rate, unit_label))
            bp.setForeground(0, QtGui.QBrush(QtGui.QColor(theme.TEXT_DIM)))
            bp.setForeground(1, QtGui.QBrush(QtGui.QColor(theme.OK)))
            item.addChild(bp)

        for child in node.children:
            item.addChild(self._build(child, db, unit_label))
        return item


class LinkStrip(QtWidgets.QFrame):
    """Shown when the HUD is linked to an in-game entity. Compact one-row status."""

    unlink = QtCore.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("link_strip")
        self.setStyleSheet(
            f"QFrame#link_strip {{"
            f"  background: #3a2f16;"
            f"  border: 1px solid {theme.ACCENT};"
            f"  border-radius: 4px;"
            f"}}"
        )
        self.setVisible(False)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(8)

        self.icon_lbl = QtWidgets.QLabel("🔗")
        self.icon_lbl.setStyleSheet(f"color: {theme.ACCENT}; font-size: 14px;")
        lay.addWidget(self.icon_lbl)

        self.text_lbl = QtWidgets.QLabel("—")
        self.text_lbl.setWordWrap(True)
        lay.addWidget(self.text_lbl, 1)

    def set_context(self, ctx: EntityContext, display_name: str, rate_text: str):
        prod = f" · +{ctx.productivity_bonus*100:.0f}% prod" if ctx.productivity_bonus > 0 else ""
        spd = f" · +{ctx.speed_bonus*100:.0f}% speed" if ctx.speed_bonus > 0 else ""
        recipe = f"<b>{ctx.recipe or '(no recipe set)'}</b>" if ctx.recipe else "<i>(idle — no recipe set)</i>"
        self.text_lbl.setText(
            f"<b>{display_name}</b> → {recipe}<br>"
            f"<span style='color:{theme.TEXT_DIM}'>running at {rate_text}{prod}{spd}</span>"
        )
        self.setVisible(True)

    def clear(self):
        self.setVisible(False)


class HudWindow(QtWidgets.QWidget):
    def __init__(self, db: DB):
        super().__init__()
        self.db = db
        self.engine = Engine(db)
        self._last_solution: Solution | None = None
        self._linked: EntityContext | None = None

        self.setObjectName("root")
        self.setWindowTitle("Factorio HUD")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
        )
        self.setWindowOpacity(0.96)
        self.resize(560, 720)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.titlebar = TitleBar(self)
        root.addWidget(self.titlebar)
        self.titlebar.pin_btn.toggled.connect(self._toggle_pin)
        self.titlebar.settings_btn.clicked.connect(self._toggle_settings)
        self.titlebar.follow_btn.toggled.connect(self._toggle_follow)

        self.bridge = Bridge(parent=self)
        self.bridge.context_changed.connect(self._on_context)
        self.bridge.context_cleared.connect(self._on_context_cleared)
        self.bridge.status_changed.connect(self._on_bridge_status)

        body = QtWidgets.QWidget()
        body_lay = QtWidgets.QVBoxLayout(body)
        body_lay.setContentsMargins(12, 10, 12, 12)
        body_lay.setSpacing(8)
        root.addWidget(body, 1)

        # --- launch row ---
        launch_row = QtWidgets.QHBoxLayout()
        launch_row.setSpacing(6)
        self.launch_btn = QtWidgets.QPushButton("▶ Launch Factorio")
        self.launch_btn.setObjectName("accent")
        self.launch_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.launch_btn.clicked.connect(self._on_launch)
        launch_row.addWidget(self.launch_btn, 1)

        self.status_lbl = QtWidgets.QLabel("—")
        self.status_lbl.setObjectName("dim")
        launch_row.addWidget(self.status_lbl)
        body_lay.addLayout(launch_row)

        # Link strip (hidden unless the bridge mod broadcasts an entity focus).
        self.link_strip = LinkStrip()
        body_lay.addWidget(self.link_strip)

        # --- product / rate inputs ---
        in_section = QtWidgets.QLabel("PRODUCTION TARGET")
        in_section.setObjectName("section")
        body_lay.addWidget(in_section)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(6)

        grid.addWidget(QtWidgets.QLabel("Produce"), 0, 0)
        self.product_combo = SearchableCombo()
        self._populate_products()
        grid.addWidget(self.product_combo, 0, 1, 1, 3)

        grid.addWidget(QtWidgets.QLabel("Rate"), 1, 0)
        self.rate_spin = QtWidgets.QDoubleSpinBox()
        self.rate_spin.setRange(0.001, 1_000_000)
        self.rate_spin.setDecimals(3)
        self.rate_spin.setValue(1.0)
        self.rate_spin.setSingleStep(1.0)
        grid.addWidget(self.rate_spin, 1, 1)

        self.unit_combo = QtWidgets.QComboBox()
        self.unit_combo.addItems(list(RATE_UNITS.keys()))
        grid.addWidget(self.unit_combo, 1, 2)

        self.recipe_combo = QtWidgets.QComboBox()
        self.recipe_combo.setToolTip("Alternative recipe for the target product")
        grid.addWidget(QtWidgets.QLabel("Recipe"), 2, 0)
        grid.addWidget(self.recipe_combo, 2, 1, 1, 3)
        body_lay.addLayout(grid)

        # --- settings (hidden by default) ---
        self.settings_panel = SettingsPanel(db)
        self.settings_panel.setVisible(False)
        body_lay.addWidget(self.settings_panel)

        # --- divider ---
        divider = QtWidgets.QFrame()
        divider.setObjectName("divider")
        body_lay.addWidget(divider)

        # --- tree ---
        tree_section = QtWidgets.QLabel("PRODUCTION CHAIN")
        tree_section.setObjectName("section")
        body_lay.addWidget(tree_section)
        self.tree = ProductionTree()
        body_lay.addWidget(self.tree, 1)

        # --- totals ---
        totals_section = QtWidgets.QLabel("TOTALS")
        totals_section.setObjectName("section")
        body_lay.addWidget(totals_section)

        self.raw_lbl = QtWidgets.QLabel("—")
        self.raw_lbl.setWordWrap(True)
        self.machines_lbl = QtWidgets.QLabel("—")
        self.machines_lbl.setWordWrap(True)
        self.byp_lbl = QtWidgets.QLabel("")
        self.byp_lbl.setWordWrap(True)
        body_lay.addWidget(self.raw_lbl)
        body_lay.addWidget(self.machines_lbl)
        body_lay.addWidget(self.byp_lbl)

        # --- wire change events to recompute automatically ---
        self.product_combo.currentIndexChanged.connect(self._on_product_changed)
        self.rate_spin.valueChanged.connect(self._recompute)
        self.unit_combo.currentIndexChanged.connect(self._on_unit_changed)
        self.recipe_combo.currentIndexChanged.connect(self._recompute)
        self.settings_panel.changed.connect(self._recompute)

        # Start with a sane default: iron-plate at 60/min
        self.unit_combo.setCurrentText("/min")
        default_idx = self.product_combo.findData("automation-science-pack")
        if default_idx >= 0:
            self.product_combo.setCurrentIndex(default_idx)
        self.rate_spin.setValue(60.0)
        self._on_product_changed()

    # --- helpers ---

    def _populate_products(self):
        # Only products that have at least one recipe producing them (so the UI is useful).
        producible = [p for p in self.db.product_to_recipes.keys()
                      if p in self.db.items or p in self.db.fluids]
        producible.sort(key=lambda n: self.db.display_name(n).lower())
        for name in producible:
            self.product_combo.addItem(self.db.display_name(name), name)

    def _populate_recipes(self, product: str):
        # NOTE: callers are responsible for blocking signals if they don't want the
        # cascade — this method must NOT touch blockSignals() because it's called
        # from contexts where signals are already blocked (nested un-block would
        # re-enable them mid-sequence and recurse).
        self.recipe_combo.clear()

        is_mineable = self.db.resource_for(product) is not None
        if is_mineable:
            self.recipe_combo.addItem("(mine directly)  (default)", "__mine__")

        names = self.db.product_to_recipes.get(product) or []
        default_recipe = self.db.default_recipe_for(product)
        default_idx = 0 if is_mineable else -1
        for rn in names:
            r = self.db.recipes.get(rn)
            if not r:
                continue
            label = rn
            if not is_mineable and default_recipe and rn == default_recipe.name:
                default_idx = self.recipe_combo.count()
                label += "  (default)"
            self.recipe_combo.addItem(label, rn)

        if default_idx < 0:
            default_idx = 0
        self.recipe_combo.setCurrentIndex(default_idx)

    # --- slots ---

    def _on_launch(self):
        if launcher.launch():
            self.status_lbl.setText("Launching Factorio…")
            QtCore.QTimer.singleShot(2500, self._refresh_status)
        else:
            self.status_lbl.setText("Factorio.app not found")

    def _refresh_status(self):
        self.status_lbl.setText("Factorio: running" if launcher.is_running() else "—")

    def _toggle_pin(self, on: bool):
        flags = self.windowFlags()
        if on:
            flags |= QtCore.Qt.WindowType.WindowStaysOnTopHint
            self.titlebar.pin_btn.setToolTip("Always on top (on)")
        else:
            flags &= ~QtCore.Qt.WindowType.WindowStaysOnTopHint
            self.titlebar.pin_btn.setToolTip("Always on top (off)")
        self.setWindowFlags(flags)
        self.show()

    def _toggle_settings(self):
        self.settings_panel.setVisible(not self.settings_panel.isVisible())

    def _on_product_changed(self):
        key = self.product_combo.currentData()
        if not key:
            return
        self.recipe_combo.blockSignals(True)
        try:
            self._populate_recipes(key)
        finally:
            self.recipe_combo.blockSignals(False)
        self._recompute()

    def _on_unit_changed(self):
        # Re-render only; the engine still works in /s internally.
        if self._last_solution:
            self._display(self._last_solution)

    def _recompute(self):
        # Context mode: driven by the linked in-game entity.
        if self._linked and self._linked.is_crafter and self._linked.recipe:
            self._recompute_linked()
            return

        product = self.product_combo.currentData()
        if not product:
            return
        unit_label = self.unit_combo.currentText()
        rate_items_per_sec = self.rate_spin.value() * RATE_UNITS[unit_label]

        recipe_for: dict[str, str] = {}
        picked_recipe = self.recipe_combo.currentData()
        if picked_recipe:
            recipe_for[product] = picked_recipe

        sol = self.engine.solve(
            product, rate_items_per_sec,
            recipe_for=recipe_for,
            machine_for_category=self.settings_panel.machine_for_category(),
            drill_for_category=self.settings_panel.drill_for_category(),
        )
        self._last_solution = sol
        self._display(sol)

    def _recompute_linked(self):
        ctx = self._linked
        assert ctx is not None and ctx.recipe
        recipe = self.db.recipes.get(ctx.recipe)
        if recipe is None:
            return
        # Which product of the recipe does this entity "produce"? Use main_product.
        product = recipe.main_product
        if not product:
            return
        out = recipe.output_of(product)
        if not out:
            return

        # Rate this ONE entity produces at its effective crafting_speed + prod bonus.
        prod = ctx.productivity_bonus if recipe.allow_productivity else 0.0
        boosted = max(0.0, out.effective_amount - out.ignored_by_productivity)
        effective_output = boosted * (1 + prod) + out.ignored_by_productivity
        rate_per_sec = (ctx.crafting_speed / recipe.time) * effective_output

        # Reflect in the input fields (readonly while linked).
        self._mirror_inputs(product, recipe.name, rate_per_sec)

        sol = self.engine.solve(
            product, rate_per_sec,
            recipe_for={product: recipe.name},
            machine_for_recipe={recipe.name: ctx.name},
            machine_for_category=self.settings_panel.machine_for_category(),
            drill_for_category=self.settings_panel.drill_for_category(),
            productivity_for_recipe={recipe.name: prod},
            machine_speed_for_recipe={recipe.name: ctx.crafting_speed},
        )
        self._last_solution = sol
        self._display(sol)
        unit_label = self.unit_combo.currentText()
        self.link_strip.set_context(
            ctx,
            self.db.display_name(ctx.name),
            fmt_rate(rate_per_sec, unit_label),
        )

    def _mirror_inputs(self, product: str, recipe: str, rate_per_sec: float):
        """Push the linked target into the manual inputs so the UI reflects reality.
        Keeps them disabled while linked."""
        for w in (self.product_combo, self.rate_spin, self.recipe_combo, self.unit_combo):
            w.blockSignals(True)
        idx = self.product_combo.findData(product)
        if idx >= 0:
            self.product_combo.setCurrentIndex(idx)
        self._populate_recipes(product)
        ridx = self.recipe_combo.findData(recipe)
        if ridx >= 0:
            self.recipe_combo.setCurrentIndex(ridx)
        unit_label = self.unit_combo.currentText()
        self.rate_spin.setValue(rate_per_sec / RATE_UNITS[unit_label])
        for w in (self.product_combo, self.rate_spin, self.recipe_combo, self.unit_combo):
            w.blockSignals(False)

    # --- bridge handlers ---

    def _on_context(self, ctx: EntityContext):
        self._linked = ctx
        self._set_inputs_enabled(False)
        self._recompute()

    def _on_context_cleared(self):
        self._linked = None
        self.link_strip.clear()
        self._set_inputs_enabled(True)
        self._recompute()

    def _on_bridge_status(self, msg: str):
        # Only overwrite the status line when we don't have a more immediate Factorio
        # launch status to show.
        if not self.status_lbl.text().startswith("Launching"):
            self.status_lbl.setText(msg)

    def _set_inputs_enabled(self, on: bool):
        for w in (self.product_combo, self.rate_spin, self.unit_combo, self.recipe_combo):
            w.setDisabled(not on)

    def _toggle_follow(self, on: bool):
        self.bridge.set_enabled(on)
        self.titlebar.follow_btn.setToolTip(
            f"Follow in-game focus ({'on' if on else 'off'})"
        )
        if not on:
            # User turned follow off — immediately fall back to manual.
            self._on_context_cleared()

    def _display(self, sol: Solution):
        unit_label = self.unit_combo.currentText()
        self.tree.populate(sol.root, self.db, unit_label)

        raws = ", ".join(
            f"{self.db.display_name(k)}: {fmt_rate(v, unit_label)}"
            for k, v in sorted(sol.raw_totals.items(), key=lambda kv: -kv[1])
            if v > 0
        )
        self.raw_lbl.setText(f"Raw inputs — {raws}" if raws else "Raw inputs — —")

        machines = ", ".join(
            f"{fmt_count(v)}× {self.db.display_name(k)}"
            for k, v in sorted(sol.machine_totals.items(), key=lambda kv: -kv[1])
            if v > 0.0005
        )
        self.machines_lbl.setText(f"Machines — {machines}" if machines else "Machines — —")

        byps = ", ".join(
            f"{self.db.display_name(k)} +{fmt_rate(v, unit_label)}"
            for k, v in sorted(sol.byproduct_totals.items(), key=lambda kv: -kv[1])
            if v > 0
        )
        self.byp_lbl.setText(f"Byproducts — {byps}" if byps else "")
