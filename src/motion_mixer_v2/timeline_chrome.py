"""Toolbar, output-range badge, and compact clip inspector wrapping TimelinePanel."""
from PySide6 import QtCore, QtWidgets

from . import timeline_model as model
from .strings import tr
from .timeline_panel import PlaybarKeyFilter, TimelinePanel


def _fmt(value):
    rounded = round(value)
    return str(rounded) if abs(value - rounded) < 1e-6 else f'{value:.2f}'.rstrip('0').rstrip('.')


class _RangeDialog(QtWidgets.QDialog):
    def __init__(self, mode, first, last, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr('range_dialog_title'))
        layout = QtWidgets.QVBoxLayout(self)
        self.mode = QtWidgets.QComboBox(self)
        self.mode.addItem(tr('range_mode_input'), 'input')
        self.mode.addItem(tr('range_mode_manual'), 'manual')
        self.mode.setCurrentIndex(1 if mode == 'manual' else 0)
        layout.addWidget(self.mode)
        row = QtWidgets.QHBoxLayout()
        self.first = QtWidgets.QSpinBox(self)
        self.first.setRange(-100000, 100000)
        self.first.setValue(int(first))
        self.last = QtWidgets.QSpinBox(self)
        self.last.setRange(-100000, 100000)
        self.last.setValue(int(last))
        row.addWidget(self.first)
        row.addWidget(QtWidgets.QLabel('–', self))
        row.addWidget(self.last)
        layout.addLayout(row)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.mode.currentIndexChanged.connect(self._sync_enabled)
        self._sync_enabled()

    def _sync_enabled(self):
        manual = self.mode.currentData() == 'manual'
        self.first.setEnabled(manual)
        self.last.setEnabled(manual)


class TimelineContainer(QtWidgets.QWidget):
    """Wraps TimelinePanel with a compact top toolbar and bottom clip inspector."""

    def __init__(self, context=None, root=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr('panel_title'))
        self.panel = TimelinePanel(context=context, root=root, parent=self)
        self._updating = False

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # --- Top toolbar ---
        bar = QtWidgets.QWidget(self)
        bar_layout = QtWidgets.QHBoxLayout(bar)
        bar_layout.setContentsMargins(6, 3, 6, 3)
        bar_layout.setSpacing(6)

        self.filter_edit = QtWidgets.QLineEdit(bar)
        self.filter_edit.setPlaceholderText(tr('filter_placeholder'))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMaximumWidth(180)
        self.filter_edit.textChanged.connect(self.panel.set_filter_text)
        bar_layout.addWidget(self.filter_edit)

        self.selected_only_btn = QtWidgets.QToolButton(bar)
        self.selected_only_btn.setText(tr('selected_only'))
        self.selected_only_btn.setCheckable(True)
        self.selected_only_btn.toggled.connect(self.panel.set_selected_only)
        bar_layout.addWidget(self.selected_only_btn)

        self.snap_btn = QtWidgets.QToolButton(bar)
        self.snap_btn.setText(tr('snap_toggle'))
        self.snap_btn.setCheckable(True)
        self.snap_btn.setChecked(True)
        self.snap_btn.toggled.connect(self.panel.set_snap_enabled)
        bar_layout.addWidget(self.snap_btn)

        bar_layout.addStretch(1)

        self.range_btn = QtWidgets.QPushButton(bar)
        self.range_btn.setFlat(True)
        self.range_btn.clicked.connect(self._edit_output_range)
        bar_layout.addWidget(self.range_btn)
        layout.addWidget(bar)

        # --- Scroll area with TimelinePanel ---
        self.scroll = QtWidgets.QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.panel)
        self.panel.set_scroll_area(self.scroll)
        self.scroll._playbar_key_filter = PlaybarKeyFilter(self.scroll, self.panel)
        self.scroll.verticalScrollBar().valueChanged.connect(self.panel.update)
        layout.addWidget(self.scroll, 1)

        # --- Bottom compact clip inspector ---
        self.inspector = QtWidgets.QWidget(self)
        insp_root = QtWidgets.QVBoxLayout(self.inspector)
        insp_root.setContentsMargins(6, 4, 6, 4)
        insp_root.setSpacing(3)

        row1 = QtWidgets.QHBoxLayout()
        row1.setSpacing(6)
        self._num_fields = {}
        for key, label_key, width in (
            ('start', 'prop_start', 46),
            ('duration', 'prop_duration', 46),
            ('speed', 'prop_speed', 46),
            ('ease_in', 'prop_ease_in', 40),
            ('ease_out', 'prop_ease_out', 40),
            ('stagger', 'prop_stagger', 40),
        ):
            row1.addWidget(QtWidgets.QLabel(tr(label_key), self.inspector))
            edit = QtWidgets.QLineEdit(self.inspector)
            edit.setFixedWidth(width)
            edit.editingFinished.connect(lambda k=key, e=edit: self._commit_number(k, e))
            self._num_fields[key] = edit
            row1.addWidget(edit)

        row1.addStretch(1)
        insp_root.addLayout(row1)

        # Compact stagger / chain + hold/reverse toggles (fits cleanly even at narrow widths)
        row2 = QtWidgets.QHBoxLayout()
        row2.setSpacing(6)
        self._toggles = {}
        for key, label_key in (
            ('reverse', 'prop_reverse'),
            ('pre_hold', 'prop_pre_hold'),
            ('post_hold', 'prop_post_hold'),
        ):
            cb = QtWidgets.QCheckBox(tr(label_key), self.inspector)
            cb.setTristate(True)
            cb.clicked.connect(lambda _checked=False, k=key, box=cb: self._commit_toggle(k, box))
            self._toggles[key] = cb
            row2.addWidget(cb)
        row2.addSpacing(10)
        self.stagger_mode = QtWidgets.QComboBox(self.inspector)
        self.stagger_mode.addItem(tr('stagger_mode_start'), 'start')
        self.stagger_mode.addItem(tr('stagger_mode_chain'), 'chain')
        row2.addWidget(self.stagger_mode)
        self.stagger_spin = QtWidgets.QSpinBox(self.inspector)
        self.stagger_spin.setRange(-10000, 10000)
        self.stagger_spin.setValue(3)
        self.stagger_spin.setFixedWidth(56)
        row2.addWidget(self.stagger_spin)
        self.stagger_btn = QtWidgets.QPushButton(tr('stagger_apply'), self.inspector)
        self.stagger_btn.clicked.connect(self._apply_stagger)
        row2.addWidget(self.stagger_btn)
        row2.addStretch(1)
        insp_root.addLayout(row2)

        layout.addWidget(self.inspector)

        self.panel.selectionChanged.connect(self._sync_ui)
        self.panel.displayChanged.connect(self._sync_ui)
        self._sync_ui()

    def _sync_ui(self):
        self._updating = True
        try:
            sections = self.panel._display.sections
            if sections:
                sec = sections[0]
                first = int(round(self.panel._display.first))
                last = int(round(self.panel._display.last))
                if sec.output_mode == 'manual':
                    self.range_btn.setText(tr('range_manual_badge', first=sec.output_range[0], last=sec.output_range[1]))
                elif self.panel._stage_range:
                    self.range_btn.setText(tr('range_input_badge', first=first, last=last))
                else:
                    self.range_btn.setText(tr('range_default_badge', first=first, last=last))
                self.range_btn.setEnabled(True)
            else:
                self.range_btn.setText('')
                self.range_btn.setEnabled(False)

            items = self.panel.selected_row_items()
            has_items = bool(items)
            any_segmented = any(bool(row.segments) for _, row in items)
            for key, edit in self._num_fields.items():
                edit.setEnabled(has_items and (not any_segmented or key == 'stagger'))
                if not has_items:
                    edit.setText('')
                    continue
                if key == 'speed':
                    vals = []
                    for sec, row in items:
                        span = dict(sec.row_spans).get(row.index, 0.0)
                        vals.append(span / row.duration if span > 0 and row.duration > 0 else 0.0)
                    if all(v > 0 for v in vals) and max(vals) - min(vals) < 1e-4:
                        edit.setText(_fmt(vals[0]))
                    else:
                        edit.setText('—' if len(vals) > 1 else ('—' if vals[0] <= 0 else _fmt(vals[0])))
                else:
                    vals = [getattr(row, key) for _, row in items]
                    if max(vals) - min(vals) < 1e-6:
                        edit.setText(_fmt(vals[0]))
                    else:
                        edit.setText('—')

            for key, cb in self._toggles.items():
                cb.setEnabled(has_items)
                if not has_items:
                    cb.setCheckState(QtCore.Qt.CheckState.Unchecked)
                    continue
                vals = {bool(getattr(row, key)) for _, row in items}
                if len(vals) > 1:
                    cb.setCheckState(QtCore.Qt.CheckState.PartiallyChecked)
                elif next(iter(vals)):
                    cb.setCheckState(QtCore.Qt.CheckState.Checked)
                else:
                    cb.setCheckState(QtCore.Qt.CheckState.Unchecked)

            multi = len(self.panel._pick_order) >= 2
            self.stagger_mode.setEnabled(multi)
            self.stagger_spin.setEnabled(multi)
            self.stagger_btn.setEnabled(multi)
        finally:
            self._updating = False

    def _commit_number(self, key, edit):
        if self._updating:
            return
        text = edit.text().strip()
        if not text or text == '—':
            return
        try:
            value = float(text)
        except ValueError:
            self._sync_ui()
            return
        try:
            if key == 'speed':
                if value <= 0:
                    self._sync_ui()
                    return
                import hou
                items = self.panel.selected_row_items()
                with hou.undos.group(tr('edit_row_props')):
                    for sec, row in items:
                        if row.segments:
                            continue
                        span = dict(sec.row_spans).get(row.index, 0.0)
                        if span > 0:
                            dur = max(1.0, span / value)
                            ei = min(row.ease_in, dur)
                            eo = min(row.ease_out, max(0.0, dur - ei))
                            model.set_row_fields(hou.nodeBySessionId(sec.node_id), row.index,
                                                 duration=dur, ease_in=ei, ease_out=eo)
                self.panel.refresh()
            else:
                self.panel.apply_row_properties(**{key: value})
        except Exception as error:
            QtWidgets.QMessageBox.warning(self, tr('errors'), str(error))
            self._sync_ui()

    def _commit_toggle(self, key, box):
        if self._updating:
            return
        # Clicking a tri-state checkbox cycles out of PartiallyChecked into Checked/Unchecked.
        state = box.checkState()
        value = state != QtCore.Qt.CheckState.Unchecked
        box.setCheckState(QtCore.Qt.CheckState.Checked if value else QtCore.Qt.CheckState.Unchecked)
        try:
            self.panel.apply_row_properties(**{key: value})
        except Exception as error:
            QtWidgets.QMessageBox.warning(self, tr('errors'), str(error))
            self._sync_ui()

    def _apply_stagger(self):
        chain = self.stagger_mode.currentData() == 'chain'
        self.panel.stagger_selection(self.stagger_spin.value(), chain=chain)

    def _edit_output_range(self):
        import hou
        sections = self.panel._display.sections
        if not sections:
            return
        sec = sections[0]
        first = sec.output_range[0] if sec.output_mode == 'manual' else int(round(self.panel._display.first))
        last = sec.output_range[1] if sec.output_mode == 'manual' else int(round(self.panel._display.last))
        # When falling back to default 1-100 (no authored stage range), open ready to edit Manual directly.
        initial_mode = 'manual' if (sec.output_mode == 'manual' or not self.panel._stage_range) else 'input'
        dlg = _RangeDialog(initial_mode, first, last, self)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            node = hou.nodeBySessionId(sec.node_id)
            if node is not None:
                try:
                    mode = dlg.mode.currentData()
                    if mode == 'manual':
                        model.set_output_range(node, mode, dlg.first.value(), dlg.last.value())
                    else:
                        model.set_output_range(node, mode)
                    self.panel._view = None
                    self.panel.refresh()
                except Exception as error:
                    QtWidgets.QMessageBox.warning(self, tr('errors'), str(error))
