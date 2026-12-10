"""Apply temporal ease to the Animation Editor's selected keyframes."""

import weakref

import hou
import shiboken6
from PySide6 import QtCore, QtWidgets

from .strings import tr
from .cook_guard import defer_while_cooking


def apply(selection, side, influence):
    """Edit selected numeric keys. Influence is a percentage of adjacent time."""
    fraction = max(0.0, min(100.0, float(influence))) / 100.0
    # Houdini treats a zero incoming acceleration as tied to the outgoing side.
    fraction = max(fraction, 1e-12)
    count = 0
    with hou.undos.group('Ease keyframes'):
        for parm, selected in selection.items():
            keys = list(parm.keyframes())
            if not keys or not isinstance(keys[0], hou.Keyframe):
                continue
            selected_times = {key.time() for key in selected}
            changed = set()
            for index in range(len(keys) - 1):
                left, right = keys[index:index + 2]
                left_selected = left.time() in selected_times and side in ('out', 'both')
                right_selected = right.time() in selected_times and side in ('in', 'both')
                if not (left_selected or right_selected):
                    continue
                duration = right.time() - left.time()
                was_bezier = left.expression() == 'bezier()'
                if right_selected and not left_selected and (not was_bezier or not left.isAccelSet() or left.accel() == 0):
                    left.interpretAccelAsRatio(False)
                    if left.isAccelTied() and left.isAccelSet():
                        left.setInAccel(left.accel() or 1e-12)
                    left.setAccel(duration / 3)
                    changed.add(index)
                if left_selected and not right_selected:
                    incoming = (right.accel() if right.isAccelTied() else right.inAccel()) if right.isAccelSet() else 0
                    if not was_bezier or incoming == 0:
                        right.interpretAccelAsRatio(False)
                        if right.isAccelSet() and right.accel() == 0:
                            right.setAccel(1e-12)
                        right.setInAccel(duration / 3)
                        changed.add(index + 1)
            for index, key in enumerate(keys):
                if key.time() not in selected_times or not isinstance(key, hou.Keyframe):
                    continue
                key.interpretAccelAsRatio(False)
                if side in ('out', 'both') and index + 1 < len(keys):
                    if key.isSlopeTied() and key.isSlopeSet():
                        key.setInSlope(key.slope())
                    if key.isAccelTied() and key.isAccelSet():
                        key.setInAccel(key.accel() or 1e-12)
                if side in ('in', 'both') and index:
                    # Houdini ties the handles on write when either acceleration is zero.
                    if key.isAccelSet() and key.accel() == 0:
                        key.setAccel(1e-12)
                    key.setInSlopeAuto(False)
                    key.setInSlope(0.0)
                    key.setInAccel((key.time() - keys[index - 1].time()) * fraction)
                    keys[index - 1].setExpression('bezier()', hou.exprLanguage.Hscript)
                    changed.add(index - 1)
                    changed.add(index)
                if side in ('out', 'both') and index + 1 < len(keys):
                    key.setSlopeAuto(False)
                    key.setSlope(0.0)
                    key.setAccel((keys[index + 1].time() - key.time()) * fraction)
                    key.setExpression('bezier()', hou.exprLanguage.Hscript)
                    changed.add(index)
                count += 1
            if changed:
                parm.setKeyframes([keys[index] for index in sorted(changed)])
    return count


class EaseStrip(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = QtCore.QSettings('MotionMixer', 'Ease')
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(2)
        self.fields = {}
        self.sliders = {}
        for side, default in (('in', 33), ('both', 50), ('out', 33)):
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(4)
            field = QtWidgets.QSpinBox(self)
            field.setRange(0, 100)
            field.setKeyboardTracking(False)
            field.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
            field.setValue(int(self.settings.value(side, default)))
            field.setFixedWidth(52)
            slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal, self)
            slider.setRange(0, 100)
            slider.setStyleSheet('QSlider::groove:horizontal { height: 4px; background: #555; border-radius: 2px; }'
                                 'QSlider::handle:horizontal { width: 14px; margin: -5px 0; background: #ccc; border-radius: 7px; }')
            slider.setValue(field.value())
            field.valueChanged.connect(slider.setValue)
            slider.valueChanged.connect(field.setValue)
            field.valueChanged.connect(lambda value, side=side: self.settings.setValue(side, value))
            field.lineEdit().returnPressed.connect(field.interpretText)
            field.lineEdit().returnPressed.connect(lambda side=side: self.apply_selected(side))
            slider.sliderReleased.connect(lambda side=side: self.apply_selected(side))
            button = QtWidgets.QPushButton(tr(f'ease_{side}_short'), self)
            button.setFlat(True)
            button.setFixedWidth(78)
            button.setToolTip(tr('ease_' + side))
            button.clicked.connect(lambda _checked=False, side=side: self.apply_selected(side))
            self.fields[side] = field
            self.sliders[side] = slider
            row.addWidget(button)
            row.addWidget(slider, 1)
            row.addWidget(field)
            layout.addLayout(row)
        self.target_label = QtWidgets.QLabel(self)
        self.target_label.setWordWrap(True)
        self.target_label.setStyleSheet('color: #9aa; font-size: 10px;')
        layout.addWidget(self.target_label)
        offset_row = QtWidgets.QHBoxLayout()
        offset_row.setSpacing(4)
        label = QtWidgets.QPushButton(tr('offset_label'), self)
        label.setFlat(True)
        label.setMinimumWidth(48)
        label.setToolTip(tr('offset_tooltip'))
        offset_row.addWidget(label)
        offset_row.addStretch(1)
        self.offset = QtWidgets.QSpinBox(self)
        self.offset.setRange(-2147483647, 2147483647)
        self.offset.setKeyboardTracking(False)
        self.offset.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.offset.setValue(int(self.settings.value('offset', 0)))
        self.offset.setFixedWidth(52)
        self.offset.valueChanged.connect(lambda value: self.settings.setValue('offset', value))
        self.offset.lineEdit().installEventFilter(self)
        offset_row.addWidget(self.offset)
        button = QtWidgets.QPushButton(tr('offset_execute') + ' ▶', self)
        button.setFlat(True)
        button.setMinimumWidth(56)
        button.setToolTip(tr('offset_execute'))
        button.clicked.connect(self.offset_selected)
        offset_row.addWidget(button)
        layout.addLayout(offset_row)
        self.picked = QtWidgets.QLabel(self)
        self.picked.setWordWrap(True)
        self.picked.setStyleSheet('color: #888; font-size: 10px;')
        layout.addWidget(self.picked)
        layout.addStretch(1)
        self._timeline_ref = None
        self._connections = [None, None]
        connections = self._connections
        self.destroyed.connect(lambda: EaseStrip._disconnect_connections(connections))
        self._connect_focus()
        self._update_order()

    @staticmethod
    def _disconnect_connections(connections):
        for index, connection in enumerate(connections):
            if connection is not None:
                QtCore.QObject.disconnect(connection)
                connections[index] = None

    def _connect_focus(self):
        if self._connections[0] is None:
            self._connections[0] = QtWidgets.QApplication.instance().focusChanged.connect(self._focus_changed)

    def _disconnect(self):
        self._disconnect_connections(self._connections)
        self._timeline_ref = None

    def eventFilter(self, watched, event):
        if (watched is self.offset.lineEdit() and event.type() == QtCore.QEvent.Type.KeyPress
                and event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter)):
            self.offset.interpretText()
            self.offset_selected()
            return True
        return super().eventFilter(watched, event)

    def _timeline(self):
        panel = self._timeline_ref() if self._timeline_ref is not None else None
        return panel if panel is not None and shiboken6.isValid(panel) else None

    def _bind_timeline(self, panel):
        previous = self._timeline()
        if panel is previous:
            return
        if self._connections[1] is not None:
            QtCore.QObject.disconnect(self._connections[1])
            self._connections[1] = None
        self._timeline_ref = weakref.ref(panel) if panel is not None else None
        if panel is not None:
            self._connections[1] = panel.selectionChanged.connect(self._update_order)
        self._update_order()

    def _find_timeline(self):
        if not hou.isUIAvailable():
            return
        from .timeline_panel import TimelinePanel
        panels = []
        for pane in hou.ui.paneTabs():
            if pane.type() == hou.paneTabType.PythonPanel:
                root = pane.activeInterfaceRootWidget()
                panel = root.findChild(TimelinePanel) if root is not None else None
                if panel is not None:
                    panels.append(panel)
        if self._timeline() not in panels:
            self._bind_timeline(next((panel for panel in panels if panel.selection_order() or panel.selected_keyframes()),
                                     panels[0] if panels else None))

    def _focus_changed(self, _old, widget):
        if not shiboken6.isValid(self):
            return
        from .timeline_panel import TimelinePanel
        while widget is not None:
            if isinstance(widget, TimelinePanel):
                self._bind_timeline(widget)
                return
            widget = widget.parentWidget()

    def _update_order(self):
        panel = self._timeline()
        order = panel.selection_order() if panel is not None else ()
        self.picked.setText(tr('offset_picked', count=len(order), names=', '.join(order)))
        key_count = len(getattr(panel, '_selected_keys', ())) if panel is not None else 0
        self.target_label.setText(
            tr('ease_target_hint_timeline', count=key_count) if key_count else tr('ease_target_hint_editor')
        )

    def showEvent(self, event):
        super().showEvent(event)
        self._connect_focus()
        # Pane enumeration during Houdini's synchronous pane rebuild can crash.
        QtCore.QTimer.singleShot(0, self._refresh_timeline)

    @defer_while_cooking
    def _refresh_timeline(self):
        if shiboken6.isValid(self) and self.isVisible():
            self._find_timeline()
            self._update_order()

    def hideEvent(self, event):
        self._disconnect()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._disconnect()
        super().closeEvent(event)

    def offset_selected(self):
        self._find_timeline()
        panel = self._timeline()
        if panel is None or not panel.selection_order():
            hou.ui.setStatusMessage(tr('offset_none'))
            return
        count = panel.stagger_selection(self.offset.value())
        hou.ui.setStatusMessage(tr('offset_done', count=count))
        self._update_order()

    def apply_selected(self, side):
        self._find_timeline()
        panel = self._timeline()
        selection = panel.selected_keyframes() if panel is not None else {}
        if selection:
            apply(selection, side, self.fields[side].value())
            hou.ui.setStatusMessage(tr('ease_target_timeline'))
            return
        editors = [pane for pane in hou.ui.paneTabs()
                   if pane.type() == hou.paneTabType.ChannelEditor and pane.graph().selectedKeyframes()]
        if len(editors) != 1:
            if editors:
                hou.ui.setStatusMessage(tr('ease_select_one'), severity=hou.severityType.Warning)
            return
        apply(editors[0].graph().selectedKeyframes(), side, self.fields[side].value())
        hou.ui.setStatusMessage(tr('ease_target_editor'))
