"""The Qt task panel. It copies viewmodel.build(...) into widgets and sends
clicks to the controller. No pricing rules live here.

Qt comes from FreeCAD's own PySide shim (`from PySide import ...`), which maps
to PySide2 in FreeCAD 1.0 and PySide6 later. Network work never runs here: the
controller starts workers, and this panel's QTimer drains their answers on the
GUI thread.

Task panel contract used (FreeCAD source, Draft_Hatch, tag 1.0.0, read 2026-11-05):
https://raw.githubusercontent.com/FreeCAD/FreeCAD/1.0.0/src/Mod/Draft/draftguitools/gui_hatch.py
  - the panel object has .form, accept() and reject()
  - FreeCADGui.Control.showDialog(panel) shows it, FreeCADGui.Control.closeDialog() closes it
getStandardButtons() is the documented task panel hook; its exact return type in
FreeCAD 1.0 was NOT checked, so it is wrapped in try.
"""

from PySide import QtCore, QtGui

try:  # PySide2 / PySide6 keep widgets in QtWidgets; some FreeCAD shims also expose them on QtGui
    from PySide import QtWidgets
except ImportError:  # pragma: no cover
    QtWidgets = QtGui

import FreeCADGui

from . import controller, viewmodel


class PrintPricePanel:
    """The task panel object FreeCAD shows."""

    def __init__(self):
        self.settings = controller.Settings()
        self._building = False
        W = QtWidgets
        self.form = W.QWidget()
        self.form.setWindowTitle("3D Printer on Demand")
        root = W.QVBoxLayout(self.form)

        self.selection_label = self._label(root)
        self.material_box = W.QComboBox()
        for mid, text in viewmodel.material_items():
            self.material_box.addItem(text, mid)
        self.color_box = W.QComboBox()
        self.qty_box = W.QSpinBox()
        self.qty_box.setMinimum(1)
        self.qty_box.setMaximum(100000)
        self.qty_box.setValue(1)
        for caption, widget in (("Material", self.material_box), ("Color", self.color_box), ("Quantity", self.qty_box)):
            row = W.QHBoxLayout()
            row.addWidget(W.QLabel(caption))
            row.addWidget(widget)
            root.addLayout(row)
        self.color_widgets = (self.color_box,)
        self.qty_widgets = (self.qty_box,)

        self.other_label = self._label(root)
        self.quote_button = self._button(root, "Ask for a quote", lambda: controller.open_link("quote"))

        self.get_button = self._button(root, "Get a print price", self.on_get_price)
        self.consent_label = self._label(root)
        self.privacy_button = self._button(root, "Privacy policy", lambda: controller.open_link("privacy"))

        self.part_label = self._label(root)
        self.hint_label = self._label(root)
        self.busy_label = self._label(root)
        self.error_label = self._label(root)
        self.saved_label = self._label(root)
        self.upload_button = self._button(root, "Open the upload page", lambda: controller.open_link("upload"))

        self.inch_label = self._label(root)
        self.inch_yes = self._button(root, "Use inches", lambda: self.on_inches(False))
        self.inch_keep = self._button(root, "Keep this size", lambda: self.on_inches(True))

        self.price_label = self._label(root)
        self.total_label = self._label(root)
        self.tier_label = self._label(root)
        self.checks_label = self._label(root)
        self.message_label = self._label(root)
        self.order_button = self._button(root, "Order this part", self.on_order)
        self.order_busy_label = self._label(root)
        self.order_status_label = self._label(root)
        self.again_button = self._button(root, "Open it again", self.on_open_again)
        self.footer_label = self._label(root)

        self.material_box.currentIndexChanged.connect(self.on_material)
        self.color_box.currentIndexChanged.connect(self.on_color)
        self.qty_box.valueChanged.connect(self.on_quantity)

        self.timer = QtCore.QTimer(self.form)
        self.timer.setInterval(controller.TICK_MS)
        self.timer.timeout.connect(self.on_tick)
        self.timer.start()
        self.refresh()

    # -- building -------------------------------------------------------

    def _label(self, layout):
        lab = QtWidgets.QLabel("")
        lab.setWordWrap(True)
        layout.addWidget(lab)
        return lab

    def _button(self, layout, text, slot):
        b = QtWidgets.QPushButton(text)
        b.clicked.connect(slot)
        layout.addWidget(b)
        return b

    # -- task panel hooks -------------------------------------------------

    def getStandardButtons(self):
        try:
            return int(QtWidgets.QDialogButtonBox.Close)
        except Exception:  # pragma: no cover
            return None

    def accept(self):
        self.close()

    def reject(self):
        self.close()

    def close(self):
        self.timer.stop()
        controller.reset()
        FreeCADGui.Control.closeDialog()
        return True

    # -- slots ------------------------------------------------------------

    def on_material(self, _index=None):
        if self._building:
            return
        self.settings.material = self.material_box.currentData()
        self.refresh()
        controller.changed(self.settings)
        self.refresh()

    def on_color(self, _index=None):
        if self._building:
            return
        color = self.color_box.currentText()
        if color:
            self.settings.set_color(color)
            controller.changed(self.settings)
            self.refresh()

    def on_quantity(self, value=None):
        if self._building:
            return
        self.settings.quantity = int(self.qty_box.value())
        controller.changed(self.settings)
        self.refresh()

    def on_get_price(self):
        controller.get_price(self.settings)
        self.refresh()

    def on_order(self):
        controller.order(self.settings)
        self.refresh()

    def on_inches(self, keep):
        controller.use_inches(self.settings, keep=keep)
        self.refresh()

    def on_open_again(self):
        controller.open_link("order", controller.state.get("order_url") or "")

    def on_tick(self):
        self._ticks = getattr(self, "_ticks", 0) + 1
        if self._ticks % 5 == 0:  # about once a second: follow the selection in the tree
            self._set(self.selection_label, controller.selection_summary())
        controller.tick(self.refresh)

    # -- drawing ----------------------------------------------------------

    def _set(self, label, text):
        label.setText(text or "")
        label.setVisible(bool(text))

    def refresh(self):
        vm = viewmodel.build(controller.state, self.settings, controller.selection_summary())
        self._building = True
        try:
            wanted = vm["colors"]
            have = [self.color_box.itemText(i) for i in range(self.color_box.count())]
            if have != wanted:
                self.color_box.clear()
                for c in wanted:
                    self.color_box.addItem(c)
            if self.settings.color in wanted:
                self.color_box.setCurrentIndex(wanted.index(self.settings.color))
        finally:
            self._building = False

        other = vm["other"]
        self._set(self.selection_label, vm["selection_text"])
        self.color_box.setVisible(not other)
        self.qty_box.setVisible(not other)
        self._set(self.other_label, vm["other_note"] if other else "")
        self.quote_button.setVisible(other)
        self.get_button.setVisible(not other)
        self.get_button.setEnabled(vm["get_enabled"])
        self._set(self.consent_label, "" if other else vm["consent"])
        self.privacy_button.setVisible(not other)

        self._set(self.part_label, "\n".join(vm["part_lines"]))
        self._set(self.hint_label, vm["hint"])
        self._set(self.busy_label, vm["busy_text"])
        self._set(self.error_label, vm["error"])
        self._set(self.saved_label, vm["saved_to"])
        self.upload_button.setVisible(vm["show_upload"])

        self._set(self.inch_label, vm["inch"])
        self.inch_yes.setVisible(bool(vm["inch"]))
        self.inch_keep.setVisible(bool(vm["inch"]))

        note = vm["quote_note"]
        self._set(self.price_label, "\n".join(vm["price_lines"]) or note)
        self._set(self.total_label, vm["total_line"])
        self._set(self.tier_label, vm["tier"])
        self._set(self.checks_label, "\n".join([vm["checks_title"]] + vm["checks_lines"]) if vm["checks_title"] else "")
        self._set(self.message_label, vm["message"])
        if vm["show_quote_link"]:
            self.quote_button.setVisible(True)
        self.order_button.setVisible(vm["show_order"])
        self.order_button.setEnabled(vm["order_enabled"])
        self._set(self.order_busy_label, vm["order_busy_text"])
        self._set(self.order_status_label, vm["order_status"])
        self.again_button.setVisible(vm["show_open_again"])
        self._set(self.footer_label, vm["footer"])
