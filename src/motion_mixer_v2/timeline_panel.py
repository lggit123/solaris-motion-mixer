from dataclasses import dataclass, replace
import math
import traceback

from PySide6 import QtCore, QtGui, QtWidgets

from . import timeline_model as model
from . import timeline_gestures as gestures
from . import layers
from . import rows as row_codec
from .strings import tr
from .cook_guard import defer_while_cooking


_clipboard = None
_timing_clipboard = None

_CURSORS = {
    'arrow': QtCore.Qt.CursorShape.ArrowCursor,
    'split_h': QtCore.Qt.CursorShape.SplitHCursor,
    'size_h': QtCore.Qt.CursorShape.SizeHorCursor,
    'point': QtCore.Qt.CursorShape.PointingHandCursor,
    'open_hand': QtCore.Qt.CursorShape.OpenHandCursor,
    'closed_hand': QtCore.Qt.CursorShape.ClosedHandCursor,
}

_COLORS = {
    'row_divider': QtGui.QColor(255, 255, 255, 22),
    'hover_band': QtGui.QColor(255, 255, 255, 16),
    'offset_accent': QtGui.QColor(92, 184, 152),
    'curve_accent': QtGui.QColor(175, 130, 225),
    'ease_tint': QtGui.QColor(255, 255, 255, 58),
    'ease_clear': QtGui.QColor(255, 255, 255, 0),
    'bar_duration': QtGui.QColor(235, 242, 246, 200),
    'layer_edit_bg': QtGui.QColor(110, 78, 28, 175),
    'layer_edit_text': QtGui.QColor(255, 226, 156),
    'hud_bg': QtGui.QColor(24, 28, 34, 225),
    'hud_border': QtGui.QColor(135, 175, 205, 190),
    'hud_text': QtGui.QColor(245, 248, 250),
    'hold_line': QtGui.QColor(120, 175, 205, 95),
    'stagger_tail': QtGui.QColor(110, 175, 210, 75),
    'summary_bar': QtGui.QColor(110, 145, 175, 95),
    'summary_border': QtGui.QColor(150, 185, 215, 165),
    'snap_guide': QtGui.QColor(120, 235, 255, 195),
}


def _fmt_num(value):
    rounded = round(value)
    return str(rounded) if abs(value - rounded) < 1e-6 else f'{value:.1f}'


def _with_alpha(color, alpha):
    tinted = QtGui.QColor(color)
    tinted.setAlpha(alpha)
    return tinted


class PlaybarKeyFilter(QtCore.QObject):
    def __init__(self, scroll, panel):
        super().__init__(scroll)
        self.panel = panel
        self.forwarding = False
        self.widgets = (scroll, scroll.viewport(), scroll.verticalScrollBar(),
                        scroll.horizontalScrollBar(), panel)
        for widget in self.widgets:
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        kind = event.type()
        if self.forwarding:
            if kind == QtCore.QEvent.Type.ShortcutOverride:
                event.accept()
                return True
            return False
        if kind == QtCore.QEvent.Type.MouseButtonPress:
            self.panel.setFocus(QtCore.Qt.FocusReason.MouseFocusReason)
        elif (kind in (QtCore.QEvent.Type.ShortcutOverride, QtCore.QEvent.Type.KeyPress)
              and QtWidgets.QApplication.focusWidget() in self.widgets):
            local = (event.key() in (QtCore.Qt.Key.Key_Escape, QtCore.Qt.Key.Key_Home,
                                     QtCore.Qt.Key.Key_F, QtCore.Qt.Key.Key_BracketLeft,
                                     QtCore.Qt.Key.Key_BracketRight) or
                     (event.key() == QtCore.Qt.Key.Key_K and
                      bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)) or
                     bool(self.panel._selected_keys) and event.key() in
                     (QtCore.Qt.Key.Key_Delete, QtCore.Qt.Key.Key_Backspace))
            if local or self.panel._is_playbar_key(event):
                if kind == QtCore.QEvent.Type.ShortcutOverride:
                    event.accept()
                elif local:
                    if watched is self.panel:
                        return False
                    QtWidgets.QApplication.sendEvent(self.panel, event)
                else:
                    import hou
                    main = hou.qt.mainWindow()
                    # Forwarding triggers another shortcut lookup on the main window.
                    self.forwarding = True
                    main.installEventFilter(self)
                    try:
                        QtWidgets.QApplication.sendEvent(main, event)
                    finally:
                        main.removeEventFilter(self)
                        self.forwarding = False
                    event.accept()
                return True
        return False


@dataclass(frozen=True)
class DisplaySnapshot:
    sections: tuple[model.Section, ...] = ()
    selected: tuple[str, ...] = ()
    first: float = 0
    last: float = 1
    current_layer: layers.LayerId | None = None


class TimelinePanel(QtWidgets.QWidget):
    selectionChanged = QtCore.Signal()
    displayChanged = QtCore.Signal()
    LABEL_WIDTH = 220
    HEADER_HEIGHT = 30
    GROUP_HEIGHT = 22
    LAYER_HEIGHT = 26
    ROW_HEIGHT = 34

    def __init__(self, context=None, root=None, parent=None):
        super().__init__(parent)
        self._label_width = self.LABEL_WIDTH
        self._gesture = gestures.Idle()
        self._last_layout = None
        self._hover_y = None
        self._band_end = None
        self._scrub_x = None
        self._scrub_timer = QtCore.QTimer(self)
        self._scrub_timer.setSingleShot(True)
        self._scrub_timer.timeout.connect(self._flush_scrub)
        self._root = root
        self._context = context
        self._selected_bars = set()
        self._selected_keys = set()
        self._pick_order = []
        self._view = None
        self._stage_range = False
        self._snap_enabled = True
        self._filter_text = ''
        self._selected_only = False
        self._scroll_area = None
        self._internal_selection = False
        self._layer_viewer = None
        self._viewer_dragging = False
        self._layer_frame_pending = False
        self._scope_after_edit = None
        self._scope_on_activation = None
        self._collapsed_rows = set()
        self._display = DisplaySnapshot()
        self._registrations = []
        self._layer_keys = {}
        self._layer_ranges = {}
        self._active = False
        self._disposed = False
        self._queued = False
        self._keys_only = False
        self._reading = False
        self._syncing_layer = False
        self._node_callback = self._on_node_event
        self._hip_callback = self._on_hip_event
        self._range_callback = self._on_range_event
        self._playbar_callback = self._on_playbar_event
        self._refresh_error = False
        self._recursion_retried = set()
        self._notice = QtWidgets.QLabel(self)
        self._notice.setWordWrap(True)
        self._notice.hide()
        self.setMinimumWidth(500)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setWindowTitle(tr('panel_title'))
        self.activate()

    def _context_network(self):
        import hou
        context = self._root if self._root is not None else self._context
        if context is None:
            context = hou.node('/stage')
        try:
            if context is None:
                return None
            if (context.type().name() in row_codec.LAYER_TYPES or
                    context.childTypeCategory() != hou.lopNodeTypeCategory()):
                context = context.parent()
            if context.name() == 'layers' and context.parent().type().name() in row_codec.LAYER_TYPES:
                context = context.parent()
            if context.type().name() in row_codec.LAYER_TYPES:
                context = context.parent()
            return context if context.childTypeCategory() == hou.lopNodeTypeCategory() else None
        except hou.ObjectWasDeleted:
            return None

    def _display_root(self):
        import hou
        if self._root is not None:
            try:
                self._root.path()
            except hou.ObjectWasDeleted:
                return None
            return self._root
        network = self._context_network()
        return network.displayNode() if network is not None else None

    def _target_node(self):
        import hou
        if self._root is not None:
            return self._display_root()
        network = self._context_network()
        if network is None:
            return None
        try:
            selected = [node for node in network.selectedChildren()
                        if node.type().name() in row_codec.LAYER_TYPES]
            if selected:
                return next((node for node in selected if node.isCurrent()), selected[-1])
            display = network.displayNode()
        except hou.ObjectWasDeleted:
            return None
        return display if display is not None and display.type().name() in row_codec.LAYER_TYPES else None

    def set_context_node(self, node):
        previous_network = self._context_network()
        self._context = node
        if self._context_network() != previous_network:
            self._cancel_gesture()
            self._restore_layer_viewer()
            self._collapsed_rows.clear()
        self._bind_nodes()
        self.refresh()

    def set_scroll_area(self, scroll):
        self._scroll_area = scroll

    def set_filter_text(self, text):
        text = text.strip().lower()
        if text != self._filter_text:
            self._filter_text = text
            self.setMinimumHeight(self._layout()[3])
            self.update()

    def set_selected_only(self, enabled):
        enabled = bool(enabled)
        if enabled != self._selected_only:
            self._selected_only = enabled
            self.setMinimumHeight(self._layout()[3])
            self.update()

    def set_snap_enabled(self, enabled):
        self._snap_enabled = bool(enabled)

    def _row_visible(self, row, highlighted_set):
        if self._selected_only and row.index not in highlighted_set:
            return False
        if self._filter_text and self._filter_text not in row.target.lower():
            return False
        return True

    def _group_visible(self, group, highlighted_set):
        if not self._filter_text and not self._selected_only:
            return True
        return any(self._group_visible(child, highlighted_set) if isinstance(child, model.RowGroup)
                   else self._row_visible(child, highlighted_set) for child in group.children)

    def _group_summary(self, section, group):
        spans, bars = [], []
        counts = dict(section.row_stagger_counts)
        def walk(node):
            for child in node.children:
                if isinstance(child, model.RowGroup):
                    walk(child)
                else:
                    row_key = self._row_key(section, child)
                    count = counts.get(child.index, 1)
                    seg_total = len(child.segments) or 1
                    for i in range(seg_total):
                        start, dur, _, _ = self._row_values(section, child, i)
                        end = start + dur
                        if child.stagger and count > 1:
                            extra = (count - 1) * child.stagger
                            spans.append((min(start, start + extra), max(end, end + extra)))
                        else:
                            spans.append((start, end))
                        bars.append((row_key, i))
        walk(group)
        if not spans:
            return None, ()
        return (min(a for a, _ in spans), max(b for _, b in spans)), tuple(bars)

    def _plain_layout(self):
        first, last = self._view or (self._display.first, self._display.last)
        scale = max(1, self.width() - self._label_width) / max(0.01, last - first)
        entries = []
        y = 32

        self._group_labels = {}

        def append_layers(values, section, indent=0):
            nonlocal y
            for layer in values:
                entries.append(('layer', gestures.Rect(indent, y, self.width() - indent, self.LAYER_HEIGHT), section, layer))
                y += self.LAYER_HEIGHT
                for message in layer.warnings:
                    height = self.fontMetrics().boundingRect(
                        0, 0, max(1, self._label_width - indent - 24), 100000,
                        QtCore.Qt.TextFlag.TextWordWrap, message).height() + 16
                    entries.append(('warning', gestures.Rect(indent, y, self.width() - indent, height), section, message))
                    y += height

        def compact_group(group, highlighted_set):
            names = [group.path.rsplit('/', 1)[-1]]
            current = group
            while True:
                visible_children = [
                    child for child in current.children
                    if (self._group_visible(child, highlighted_set) if isinstance(child, model.RowGroup)
                        else self._row_visible(child, highlighted_set))
                ]
                if len(visible_children) == 1 and isinstance(visible_children[0], model.RowGroup):
                    current = visible_children[0]
                    names.append(current.path.rsplit('/', 1)[-1])
                else:
                    return current, '/'.join(names)

        def append_rows(values, section, grouped, highlighted_set, depth=0):
            nonlocal y
            indent = min(depth * 18, self._label_width - 100)
            for value in values:
                group = isinstance(value, model.RowGroup)
                if group and not self._group_visible(value, highlighted_set):
                    continue
                if not group and not self._row_visible(value, highlighted_set):
                    continue
                if group:
                    value, label_text = compact_group(value, highlighted_set)
                    self._group_labels[(section.node_id, value.path)] = label_text
                    entries.append(('group', gestures.Rect(indent, y, self.width() - indent, self.GROUP_HEIGHT), section, value))
                    y += self.GROUP_HEIGHT
                    if (section.node_id, value.path, None) not in self._collapsed_rows:
                        append_rows(value.children, section, grouped, highlighted_set, depth + 1)
                else:
                    entries.append(('row', gestures.Rect(indent, y, self.width() - indent, self.ROW_HEIGHT), section, value))
                    y += self.ROW_HEIGHT
                    if self._row_key(section, value) not in self._collapsed_rows:
                        append_layers(grouped.get(value.index, ()), section, indent + 24)

        if not self._notice.isHidden():
            height = self._notice.heightForWidth(self.width() - 24)
            self._notice.setGeometry(12, y, self.width() - 24, height)
            y += height + 8
        for idx, section in enumerate(self._display.sections):
            if idx == 0:
                entries.append(('header', gestures.Rect(0, self._ruler_top(), self._label_width, 32), section, None))
            else:
                entries.append(('header', gestures.Rect(0, y, self.width(), self.HEADER_HEIGHT), section, None))
                y += self.HEADER_HEIGHT
            if section.errors:
                text = tr('errors') + '\n' + '\n'.join(section.errors)
                rect = self.fontMetrics().boundingRect(0, 0, max(1, self._label_width - 24), 100000,
                                                     QtCore.Qt.TextFlag.TextWordWrap, text)
                height = rect.height() + 16
                entries.append(('error', gestures.Rect(0, y, self.width(), height), section, text))
                y += height
            if not section.collapsed:
                grouped = model.row_layers(section)
                highlighted_set = set(model.highlighted_rows(section, self._display.selected))
                append_rows(model.row_tree(section), section, grouped, highlighted_set)
                append_layers(grouped[None], section)
        result = []
        for kind, rect, section, value in entries:
            bars, keys, layer, layer_kind, summary, group_bars = (), (), None, '', None, ()
            if kind == 'row':
                bars = tuple(gestures.Bar((self._row_key(section, value), i),
                                          *self._row_values(section, value, i), segment=i)
                             for i in range(len(value.segments) or 1))
            elif kind == 'group' and (section.node_id, value.path, None) in self._collapsed_rows:
                summary, group_bars = self._group_summary(section, value)
            elif kind == 'layer':
                layer, layer_kind = value.node_id, value.kind
                keys = tuple(self._layer_keys.get(layer, ()))
            result.append(gestures.Entry(kind, rect, section, value, layer, layer_kind, bars, keys,
                                         kind == 'row' and bool(model.row_layers(section).get(value.index)),
                                         summary, group_bars))
        return (gestures.Layout(tuple(result), self._label_width, self.width(), first, scale, self._ruler_top()),
                max(100, y + 10))

    def _layout(self):
        layout, height = self._plain_layout()
        entries = [(entry.kind, QtCore.QRectF(entry.rect.x, entry.rect.y, entry.rect.width, entry.rect.height),
                    entry.section, entry.row) for entry in layout.entries]
        return entries, layout.first, layout.scale, height

    def eventFilter(self, watched, event):
        if self._layer_viewer is not None:
            if (event.type() == QtCore.QEvent.Type.MouseButtonPress and
                    self._layer_viewer[0].qtScreenGeometry().contains(event.globalPosition().toPoint())):
                self._viewer_dragging = True
            elif event.type() == QtCore.QEvent.Type.MouseButtonRelease and self._viewer_dragging:
                self._viewer_dragging = False
                if self._layer_frame_pending:
                    self._layer_frame_pending = False
                    QtCore.QTimer.singleShot(0, self._refresh_layer_frame)
        if watched is self.window() and event.type() == QtCore.QEvent.Type.WindowDeactivate:
            self._cancel_gesture()
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        window = self.window()
        if window is not self:
            window.installEventFilter(self)
        super().showEvent(event)

    def event(self, event):
        if event.type() == QtCore.QEvent.Type.Hide and self.window() is not self:
            self.window().removeEventFilter(self)
        if event.type() == QtCore.QEvent.Type.UngrabMouse and not QtWidgets.QApplication.mouseButtons():
            self._cancel_gesture(QtCore.QPointF(self.mapFromGlobal(QtGui.QCursor.pos())))
        elif event.type() in (QtCore.QEvent.Type.FocusOut, QtCore.QEvent.Type.Hide,
                              QtCore.QEvent.Type.UngrabMouse, QtCore.QEvent.Type.WindowDeactivate):
            self._cancel_gesture()
        elif event.type() == QtCore.QEvent.Type.Leave and not QtWidgets.QApplication.mouseButtons():
            self._cancel_gesture()
            if self._hover_y is not None:
                self._hover_y = None
                self.update()
            self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        if event.type() == QtCore.QEvent.Type.ToolTip:
            point = event.pos()
            if 0 <= point.x() < self._label_width:
                for kind, rect, section, value in self._layout()[0]:
                    if kind in ('group', 'row', 'layer') and rect.top() <= point.y() < rect.bottom():
                        text = (value.path if kind == 'group' else '\n'.join(filter(None, (value.target, value.warning))) if kind == 'row'
                                else '\n'.join(value.paths))
                        if text:
                            QtWidgets.QToolTip.showText(event.globalPos(), text, self)
                            return True
            elif point.x() >= self._label_width:
                hit = self._hit(point)
                if hit is not None and hit.kind == 'bar' and hit.bar is not None:
                    row = hit.row
                    spans = dict(hit.section.row_spans)
                    span = spans.get(row.index, 0.0)
                    speed_txt = f' · {span / hit.bar.duration:.2g}×' if span > 0 and hit.bar.duration > 0 else ''
                    stagger_txt = f' · {tr("prop_stagger")} {_fmt_num(row.stagger)}' if row.stagger else ''
                    text = tr('bar_tooltip', target=row.target.rsplit('/', 1)[-1] or row.target,
                              start=_fmt_num(hit.bar.start), end=_fmt_num(hit.bar.start + hit.bar.duration),
                              dur=_fmt_num(hit.bar.duration), speed=speed_txt,
                              ei=_fmt_num(hit.bar.easein), eo=_fmt_num(hit.bar.easeout),
                              pre=tr('hold_on' if row.pre_hold else 'hold_off'),
                              post=tr('hold_on' if row.post_hold else 'hold_off'),
                              stagger=stagger_txt)
                    QtWidgets.QToolTip.showText(event.globalPos(), text, self)
                    return True
            QtWidgets.QToolTip.hideText()
            event.ignore()
            return True
        return super().event(event)

    def _row_key(self, section, row):
        return section.node_id, row.target, sum(value.target == row.target
                                               for value in section.rows[:row.index - 1])

    def _bar_key(self, section, row, index):
        return (*self._row_key(section, row), index if row.segments else None)

    def _sync_selection(self):
        ordered = [key for key in self._pick_order if key in self._selected_bars]
        for section in self._display.sections:
            for row in section.rows:
                for index in range(len(row.segments) or 1):
                    key = self._bar_key(section, row, index)
                    if key in self._selected_bars and key not in ordered:
                        ordered.append(key)
        if ordered != self._pick_order:
            self._pick_order = ordered
            self.selectionChanged.emit()

    def _set_selected_keys(self, keys):
        keys = set(keys)
        if keys:
            self._selected_bars.clear()
            self._sync_selection()
        if keys != self._selected_keys:
            self._selected_keys = keys
            self.selectionChanged.emit()
        self.update()

    def _key_at(self, point):
        entries, first, scale, _ = self._layout()
        if point.x() < self._label_width:
            return None
        for kind, rect, _, layer in entries:
            if kind != 'layer' or not rect.contains(point) or abs(point.y() - rect.center().y()) > 6:
                continue
            keys = self._layer_keys.get(layer.node_id, ())
            if keys:
                frame = min(keys, key=lambda value: abs(self._label_width + (value - first) * scale - point.x()))
                if abs(self._label_width + (frame - first) * scale - point.x()) <= 6:
                    return layer.node_id, frame
        return None

    def _keys_in_rect(self, rect):
        entries, first, scale, _ = self._layout()
        return {(layer.node_id, frame)
                for kind, row, _, layer in entries if kind == 'layer'
                for frame in self._layer_keys.get(layer.node_id, ())
                if rect.contains(QtCore.QPointF(self._label_width + (frame - first) * scale, row.center().y()))}

    def _prune_key_selection(self):
        self._set_selected_keys({key for key in self._selected_keys
                                 if key[1] in self._layer_keys.get(key[0], ())})

    def selection_order(self):
        labels = []
        for node_id, target, occurrence, segment in self._pick_order:
            label = target.rsplit('/', 1)[-1] or target
            if segment is not None:
                label += f' [{segment + 1}]'
            labels.append(label)
        return tuple(labels)

    def selected_keyframes(self):
        return layers.selected_keyframes(self._selected_keys)

    def stagger_selection(self, offset, *, chain=False):
        import hou
        self.refresh()
        if not self._pick_order:
            return 0
        rows, lookup = self._batch_rows()
        selected = [lookup[key] for key in self._pick_order if key in lookup]
        if chain:
            values = model.sequence_stagger(rows, selected, offset)
        else:
            amounts = {key: offset * index for index, key in enumerate(selected)}
            values = model.batch_timing(rows, selected, 'body', amounts)
        with hou.undos.group(tr('move')):
            self._commit_batch(rows, values)
        self.refresh()
        return sum(values[key] != rows[key[0]][key[1]] for key in selected)

    def selected_row_items(self):
        items = []
        seen = set()
        for section in self._display.sections:
            for row in section.rows:
                for index in range(len(row.segments) or 1):
                    if self._bar_key(section, row, index) in self._selected_bars:
                        key = (section.node_id, row.index)
                        if key not in seen:
                            seen.add(key)
                            items.append((section, row))
        return items

    def apply_row_properties(self, **fields):
        import hou
        items = self.selected_row_items()
        if not items:
            return
        with hou.undos.group(tr('edit_row_props')):
            for section, row in items:
                node = hou.nodeBySessionId(section.node_id)
                if node is None:
                    continue
                target_fields = dict(fields)
                if row.segments:
                    for key in ('start', 'duration', 'ease_in', 'ease_out'):
                        target_fields.pop(key, None)
                if not target_fields:
                    continue
                if 'duration' in target_fields and ('ease_in' not in target_fields or 'ease_out' not in target_fields):
                    dur = target_fields['duration']
                    ei = min(row.ease_in, dur)
                    eo = min(row.ease_out, max(0.0, dur - ei))
                    target_fields.setdefault('ease_in', ei)
                    target_fields.setdefault('ease_out', eo)
                model.set_row_fields(node, row.index, **target_fields)
        self.refresh()

    def frame_selected(self):
        if not self._selected_bars:
            return
        spans = []
        first_y = None
        layout, _ = self._plain_layout()
        for entry in layout.entries:
            if entry.kind != 'row':
                continue
            for bar in entry.bars:
                key = self._bar_key(entry.section, entry.row, bar.segment)
                if key in self._selected_bars:
                    spans.append((bar.start, bar.start + bar.duration))
                    if first_y is None:
                        first_y = int(entry.rect.y + entry.rect.height / 2)
        if not spans:
            return
        lo = min(a for a, _ in spans)
        hi = max(b for _, b in spans)
        pad = max(5.0, (hi - lo) * 0.15)
        self._view = self._clamp_view(lo - pad, hi + pad)
        if self._scroll_area is not None and first_y is not None:
            self._scroll_area.ensureVisible(0, first_y, 0, 60)
        self.update()

    def align_selected(self, edge):
        import hou
        if not self._selected_bars:
            return
        frame = round(hou.frame())
        rows, lookup = self._batch_rows()
        selected = [lookup[key] for key in self._pick_order if key in lookup]
        if not selected:
            return
        amounts = {}
        for key in selected:
            start, dur, _, _ = rows[key[0]][key[1]]
            amounts[key] = (frame - start) if edge == 'start' else (frame - (start + dur))
        values = model.batch_timing(rows, selected, 'body', amounts)
        with hou.undos.group(tr('align_start' if edge == 'start' else 'align_end')):
            self._commit_batch(rows, values)
        self.refresh()

    def cut_selected_at_playhead(self):
        import hou
        if not self._selected_bars:
            return
        frame = hou.frame()
        cut_items = []
        for sec in self._display.sections:
            for item in sec.rows:
                for index in range(len(item.segments) or 1):
                    if self._bar_key(sec, item, index) in self._selected_bars:
                        start, dur, _, _ = self._row_values(sec, item, index)
                        if start < frame < start + dur:
                            cut_items.append((sec, item, index))
        if not cut_items:
            return
        with hou.undos.group(tr('cut_segment')):
            for sec, item, index in sorted(cut_items, key=lambda v: (v[0].node_id, v[1].index, -v[2])):
                model.cut_segment(hou.nodeBySessionId(sec.node_id), item.index, index, frame)
        self._selected_bars.clear()
        self._sync_selection()
        self.refresh()

    def _scroll_to_selected(self):
        if self._scroll_area is None or not self._display.selected:
            return
        layout, _ = self._plain_layout()
        highlighted = {sec.node_id: set(model.highlighted_rows(sec, self._display.selected))
                       for sec in self._display.sections}
        for entry in layout.entries:
            if entry.kind == 'row' and entry.row.index in highlighted.get(entry.section.node_id, ()):
                self._scroll_area.ensureVisible(0, int(entry.rect.y + entry.rect.height / 2), 0, 40)
                return
            if entry.kind == 'group' and (entry.section.node_id, entry.row.path, None) in self._collapsed_rows:
                prefix = entry.row.path + '/'
                if any(p == entry.row.path or p.startswith(prefix) for p in self._display.selected):
                    self._scroll_area.ensureVisible(0, int(entry.rect.y + entry.rect.height / 2), 0, 40)
                    return

    def _batch_rows(self):
        rows, lookup = {}, {}
        for section in self._display.sections:
            for row in section.rows:
                key = self._row_key(section, row)
                rows[key] = tuple(self._row_values(section, row, i) for i in range(len(row.segments) or 1))
                for i in range(len(row.segments) or 1):
                    lookup[self._bar_key(section, row, i)] = (key, i)
        return rows, lookup

    def _commit_batch(self, rows, values):
        import hou
        for (key, index), timing in values.items():
            node_id, target, occurrence = key
            section = next(s for s in self._display.sections if s.node_id == node_id)
            row = [r for r in section.rows if r.target == target][occurrence]
            node = hou.nodeBySessionId(node_id)
            names = ('start', 'duration', 'ease_in', 'ease_out')
            changed = {name: value for name, value, old in
                       zip(names, timing, rows[key][index]) if value != old}
            if changed:
                if row.segments:
                    row_codec.write_segment(node, row.index, index, **changed)
                else:
                    row_codec.write_row(node, row.index, **changed)

    def _item_add_rect(self, header):
        return QtCore.QRectF(self._label_width - 72, header.top() + (header.height() - 24) / 2, 64, 24)

    def _selected_paths(self, node):
        import hou
        viewer = self._layer_viewer[0] if self._layer_viewer is not None else (
            hou.ui.paneTabOfType(hou.paneTabType.SceneViewer) if hou.isUIAvailable() else None)
        return tuple(viewer.currentSceneGraphSelection()) if viewer is not None else model.selected_paths(node)

    def _row_values(self, section, row, index=0):
        if isinstance(self._gesture, gestures.Bars):
            key = (self._row_key(section, row), index)
            values = dict(self._gesture.values)
            if key in values:
                return values[key]
        if row.segments:
            segment = row.segments[index]
            return segment.start, segment.duration, segment.ease_in, segment.ease_out
        return row.start, row.duration, row.ease_in, row.ease_out

    def _bar(self, rect, first, scale, values):
        box, easein, easeout = gestures.bar_geometry(self._label_width, first, scale, rect.top(), *values)
        return QtCore.QRectF(box.x, box.y, box.width, box.height), easein, easeout

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), self.palette().window())
        layout_obj, height = self._plain_layout()
        entries = [(e.kind, QtCore.QRectF(e.rect.x, e.rect.y, e.rect.width, e.rect.height), e.section, e.row, e.summary)
                   for e in layout_obj.entries]
        first, scale = layout_obj.first, layout_obj.scale
        if not entries:
            painter.setPen(self.palette().text().color())
            painter.drawText(self.rect().adjusted(20, 20, -20, -20),
                             QtCore.Qt.TextFlag.TextWordWrap, tr('empty'))
        step = 10 ** math.floor(math.log10(70 / scale))
        if step * scale < 40:
            step *= 5
        last = first + (self.width() - self._label_width) / scale
        frame = math.ceil(first / step) * step
        painter.save()
        painter.setClipRect(QtCore.QRectF(self._label_width, 0, self.width() - self._label_width, height))
        painter.setPen(self.palette().mid().color())
        while frame <= last:
            x = self._label_width + (frame - first) * scale
            painter.drawLine(QtCore.QPointF(x, 24), QtCore.QPointF(x, height))
            frame += step
        painter.restore()
        selected = self._display.selected
        grouped_layers = {section.node_id: model.row_layers(section) for section in self._display.sections}
        highlighted_rows = {section.node_id: set(model.highlighted_rows(section, selected))
                            for section in self._display.sections}

        def group_selected(section, group):
            return any(group_selected(section, child) if isinstance(child, model.RowGroup) else
                       child.index in highlighted_rows[section.node_id] or
                       any(layer.node_id == self._display.current_layer
                           for layer in grouped_layers[section.node_id].get(child.index, ()))
                       for child in group.children)

        clip_top = event.rect().top()
        clip_bottom = event.rect().bottom()
        for kind, rect, section, value, summary in entries:
            if rect.bottom() < clip_top or rect.top() > clip_bottom:
                continue
            if kind == 'header':
                if self._display.sections and section is self._display.sections[0]:
                    continue
                self._paint_header_cell(painter, rect, section)
            elif kind == 'group':
                highlighted = group_selected(section, value)
                if highlighted:
                    color = self.palette().highlight().color()
                    painter.fillRect(rect, QtGui.QColor(round(color.red() * .1), round(color.green() * .1),
                                                        round(color.blue() * .1)))
                else:
                    painter.fillRect(rect, self.palette().alternateBase())
                painter.setPen(self.palette().text().color())
                marker = tr('collapsed_marker' if (section.node_id, value.path, None) in self._collapsed_rows
                            else 'expanded_marker')
                display_name = self._group_labels.get((section.node_id, value.path), value.path.rsplit('/', 1)[-1])
                text = marker + '  ' + display_name
                text = self.fontMetrics().elidedText(text, QtCore.Qt.TextElideMode.ElideMiddle,
                                                     int(self._label_width - rect.left() - 16))
                painter.drawText(rect.adjusted(9, 0, -(self.width() - self._label_width + 9), 0),
                                 QtCore.Qt.AlignmentFlag.AlignVCenter, text)
                if summary is not None:
                    s0, s1 = summary
                    left = self._label_width + (s0 - first) * scale
                    right = max(left + 4, self._label_width + (s1 - first) * scale)
                    bar_h = max(12, rect.height() - 6)
                    painter.save()
                    painter.setClipRect(QtCore.QRectF(self._label_width, rect.top(),
                                                      self.width() - self._label_width, rect.height()))
                    painter.setPen(QtGui.QPen(_COLORS['summary_border'], 1))
                    painter.setBrush(_COLORS['summary_bar'])
                    painter.drawRoundedRect(QtCore.QRectF(left, rect.top() + (rect.height() - bar_h) / 2, right - left, bar_h), 3, 3)
                    painter.restore()
                painter.setPen(_COLORS['row_divider'])
                painter.drawLine(QtCore.QPointF(rect.left(), rect.bottom()),
                                 QtCore.QPointF(self.width(), rect.bottom()))
            elif kind == 'layer':
                painter.fillRect(rect, self.palette().highlight() if value.node_id == self._display.current_layer
                                 else self.palette().base())
                if self._hover_y == rect.top():
                    painter.fillRect(rect, _COLORS['hover_band'])
                accent = _COLORS['curve_accent' if value.kind == 'curve' else 'offset_accent']
                painter.fillRect(QtCore.QRectF(rect.left() + 4, rect.top() + 4, 3, max(4, rect.height() - 8)),
                                 _with_alpha(accent, 95) if value.bypassed else accent)
                text_color = (_with_alpha(self.palette().text().color(), 115) if value.bypassed
                              else self.palette().text().color())
                painter.setPen(text_color)
                checkbox = QtCore.QRectF(rect.left() + 12, rect.top() + (rect.height() - 16) / 2, 16, 16)
                painter.drawRect(checkbox)
                if not value.bypassed:
                    painter.drawText(checkbox, QtCore.Qt.AlignmentFlag.AlignCenter, '✓')
                text = tr('curve_short' if value.kind == 'curve' else 'layer_short') + ' / ' + value.name
                owners = grouped_layers[section.node_id]
                if value in owners[None]:
                    text += '   ' + ' '.join(path.rsplit('/', 1)[-1] for path in value.paths)
                text = self.fontMetrics().elidedText(text, QtCore.Qt.TextElideMode.ElideRight, max(0, int(self._label_width - rect.left()) - 48))
                painter.drawText(rect.adjusted(38, 0, -(self.width() - self._label_width + 8), 0), QtCore.Qt.AlignmentFlag.AlignVCenter, text)
                keys = self._layer_keys.get(value.node_id, ())
                if keys:
                    intervals, output_range = self._layer_ranges[value.node_id]
                    y = rect.center().y()
                    painter.save()
                    painter.setClipRect(QtCore.QRectF(self._label_width, rect.top(),
                                                      self.width() - self._label_width, rect.height()))
                    line_color = QtGui.QColor(135, 145, 150, 90 if value.bypassed else 255)
                    painter.setPen(QtGui.QPen(line_color, 1))
                    painter.drawLine(QtCore.QPointF(self._label_width + (keys[0] - first) * scale, y),
                                     QtCore.QPointF(self._label_width + (keys[-1] - first) * scale, y))
                    painter.setPen(QtCore.Qt.PenStyle.NoPen)
                    for frame in keys:
                        selected_key = (value.node_id, frame) in self._selected_keys
                        delta = self._gesture.delta if selected_key and isinstance(self._gesture, gestures.Keys) else 0
                        x = self._label_width + (frame + delta - first) * scale
                        color = (QtGui.QColor(255, 255, 255) if selected_key
                                 else QtGui.QColor(245, 210, 110) if layers.key_in_range(frame, intervals, output_range)
                                 else QtGui.QColor(190, 105, 78))
                        if value.bypassed:
                            color = _with_alpha(color, 185 if selected_key else 115)
                        painter.setBrush(color)
                        painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y - 5), QtCore.QPointF(x + 5, y),
                                                            QtCore.QPointF(x, y + 5), QtCore.QPointF(x - 5, y)]))
                    painter.restore()
                painter.setPen(_COLORS['row_divider'])
                painter.drawLine(QtCore.QPointF(rect.left(), rect.bottom()),
                                 QtCore.QPointF(self.width(), rect.bottom()))
            elif kind == 'warning':
                painter.fillRect(rect, QtGui.QColor(95, 72, 26))
                painter.setPen(QtGui.QColor(255, 223, 145))
                painter.drawText(rect.adjusted(12, 8, -(self.width() - self._label_width + 12), -8),
                                 QtCore.Qt.TextFlag.TextWordWrap, value)
            elif kind == 'error':
                painter.fillRect(rect, QtGui.QColor(100, 42, 35))
                painter.setPen(QtGui.QColor(255, 220, 210))
                painter.drawText(rect.adjusted(12, 8, -(self.width() - self._label_width + 12), -8),
                                 QtCore.Qt.TextFlag.TextWordWrap, value)
            else:
                row = value
                highlighted = row.index in highlighted_rows[section.node_id]
                if self._hover_y == rect.top():
                    painter.fillRect(rect, _COLORS['hover_band'])
                if highlighted:
                    name_rect = QtCore.QRectF(rect.left(), rect.top(),
                                              max(0, self._label_width - rect.left()), rect.height())
                    painter.fillRect(name_rect, _with_alpha(self.palette().highlight().color(), 58))
                    painter.fillRect(QtCore.QRectF(rect.left(), rect.top(), 2, rect.height()),
                                     QtGui.QColor(255, 208, 90))
                painter.setPen(self.palette().text().color())
                target = row.target.strip()
                label = tr('row', index=row.index, target=(target.rsplit('/', 1)[-1]
                                                          if target in row.paths else row.target))
                if row.warning:
                    painter.setPen(QtGui.QColor(255, 195, 70))
                    painter.drawText(QtCore.QRectF(self._label_width - 25, rect.top(), 20, rect.height()),
                                     QtCore.Qt.AlignmentFlag.AlignCenter, '⚠')
                    painter.setPen(self.palette().text().color())
                nested = bool(grouped_layers[section.node_id].get(row.index))
                if nested:
                    marker = tr('collapsed_marker' if self._row_key(section, row) in self._collapsed_rows
                                else 'expanded_marker')
                    painter.drawText(rect.adjusted(9, 0, -9, 0), QtCore.Qt.AlignmentFlag.AlignVCenter, marker)
                label = self.fontMetrics().elidedText(label, QtCore.Qt.TextElideMode.ElideRight,
                                                     int(self._label_width - rect.left() - (38 if nested else 16) - (24 if row.warning else 0)))
                painter.drawText(rect.adjusted(31 if nested else 9, 0, -(self.width() - self._label_width + 9), 0),
                                 QtCore.Qt.AlignmentFlag.AlignVCenter, label)
                painter.save()
                painter.setClipRect(QtCore.QRectF(self._label_width, 0, self.width() - self._label_width, height))
                row_vals = [self._row_values(section, row, i) for i in range(len(row.segments) or 1)]
                bars = [self._bar(rect, first, scale, vals) for vals in row_vals]
                row_spans = dict(section.row_spans)
                row_counts = dict(section.row_stagger_counts)
                action_span = row_spans.get(row.index, 0.0)
                stagger_count = row_counts.get(row.index, 1)
                mid_y = rect.top() + 18.5
                if bars:
                    painter.setPen(QtGui.QPen(_COLORS['hold_line'], 1.5))
                    if row.pre_hold and bars[0][0].left() > self._label_width:
                        painter.drawLine(QtCore.QPointF(self._label_width, mid_y),
                                         QtCore.QPointF(bars[0][0].left(), mid_y))
                    if row.post_hold and bars[-1][0].right() < self.width():
                        painter.drawLine(QtCore.QPointF(bars[-1][0].right(), mid_y),
                                         QtCore.QPointF(self.width(), mid_y))
                    if row.stagger and stagger_count > 1:
                        tail_delta = (stagger_count - 1) * row.stagger * scale
                        if tail_delta > 0:
                            tail_rect = QtCore.QRectF(bars[-1][0].right(), bars[-1][0].top() + 4,
                                                      tail_delta, bars[-1][0].height() - 8)
                        else:
                            tail_rect = QtCore.QRectF(bars[0][0].left() + tail_delta, bars[0][0].top() + 4,
                                                      -tail_delta, bars[0][0].height() - 8)
                        painter.fillRect(tail_rect, _COLORS['stagger_tail'])
                painter.setPen(QtGui.QPen(QtGui.QColor(96, 154, 187), 2))
                for left, right in zip(bars, bars[1:]):
                    painter.drawLine(left[0].center().toPoint(), right[0].center().toPoint())
                for index, ((bar, easein, easeout), vals) in enumerate(zip(bars, row_vals)):
                    _, duration, easein_val, easeout_val = vals
                    selected_bar = self._bar_key(section, row, index) in self._selected_bars
                    color = (QtGui.QColor(255, 255, 255) if selected_bar
                             else QtGui.QColor(255, 208, 90) if highlighted else QtGui.QColor(96, 154, 187))
                    painter.setPen(QtGui.QPen(color, 3 if selected_bar else 2))
                    painter.setBrush(QtGui.QColor(68, 126, 155) if not row.reverse else QtGui.QColor(126, 90, 155))
                    painter.drawRoundedRect(bar, 3, 3)
                    if easein_val > 0 and easein > bar.left():
                        grad = QtGui.QLinearGradient(bar.left(), 0, easein, 0)
                        grad.setColorAt(0, _COLORS['ease_tint'])
                        grad.setColorAt(1, _COLORS['ease_clear'])
                        painter.fillRect(QtCore.QRectF(bar.left() + 1, bar.top() + 1,
                                                       min(bar.width() - 2, easein - bar.left()), bar.height() - 2),
                                         grad)
                    if easeout_val > 0 and easeout < bar.right():
                        grad = QtGui.QLinearGradient(easeout, 0, bar.right(), 0)
                        grad.setColorAt(0, _COLORS['ease_clear'])
                        grad.setColorAt(1, _COLORS['ease_tint'])
                        x0 = max(bar.left() + 1, easeout)
                        painter.fillRect(QtCore.QRectF(x0, bar.top() + 1,
                                                       max(0, bar.right() - 1 - x0), bar.height() - 2),
                                         grad)
                    if bar.width() >= 36:
                        label_txt = _fmt_num(duration)
                        seg_span = (action_span * abs(row.segments[index].u1 - row.segments[index].u0)
                                    if row.segments and index < len(row.segments) else action_span)
                        if bar.width() >= 76 and seg_span > 0 and duration > 0:
                            speed_val = seg_span / duration
                            prefix = '◀ ' if row.reverse else ''
                            label_txt = f'{prefix}{label_txt} · {speed_val:.2g}×'
                        elif row.reverse and bar.width() >= 48:
                            label_txt = f'◀ {label_txt}'
                        painter.setPen(_COLORS['bar_duration'])
                        painter.drawText(bar.adjusted(6, 7, -6, -1), QtCore.Qt.AlignmentFlag.AlignCenter, label_txt)
                    painter.setBrush(QtGui.QColor(235, 235, 235))
                    painter.setPen(QtCore.Qt.PenStyle.NoPen)
                    for x in (easein, easeout):
                        painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x - 5, bar.top() + 2),
                                                             QtCore.QPointF(x + 5, bar.top() + 2),
                                                             QtCore.QPointF(x, bar.top() + 10)]))
                    painter.setPen(QtGui.QColor(220, 230, 235))
                    painter.drawLine(bar.topLeft() + QtCore.QPointF(2, 12), bar.bottomLeft() + QtCore.QPointF(2, -2))
                    painter.drawLine(bar.topRight() + QtCore.QPointF(-2, 12), bar.bottomRight() + QtCore.QPointF(-2, -2))

                painter.restore()
                painter.setPen(_COLORS['row_divider'])
                painter.drawLine(QtCore.QPointF(rect.left(), rect.bottom()),
                                 QtCore.QPointF(self.width(), rect.bottom()))

        if isinstance(self._gesture, gestures.Band) and self._band_end is not None:
            painter.setPen(QtGui.QPen(self.palette().highlight().color(), 1))
            color = self.palette().highlight().color()
            color.setAlpha(45)
            painter.setBrush(color)
            painter.drawRect(QtCore.QRectF(QtCore.QPointF(*self._gesture.origin), QtCore.QPointF(*self._band_end)).normalized())

        painter.setPen(self.palette().mid().color())
        painter.drawLine(self._label_width, 0, self._label_width, height)
        import hou
        painter.setClipRect(QtCore.QRectF(self._label_width, 0, self.width() - self._label_width, height))
        painter.setPen(QtGui.QPen(QtGui.QColor(240, 100, 80), 2))
        x = self._label_width + (hou.frame() - first) * scale
        painter.drawLine(QtCore.QPointF(x, 0), QtCore.QPointF(x, height))
        if isinstance(self._gesture, gestures.Bars) and self._gesture.snap_frame is not None:
            sx = self._label_width + (self._gesture.snap_frame - first) * scale
            pen = QtGui.QPen(_COLORS['snap_guide'], 1, QtCore.Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(QtCore.QPointF(sx, 0), QtCore.QPointF(sx, height))
        self._paint_drag_hud(painter, first, scale)
        self._paint_ruler(painter, first, scale)

    def _paint_drag_hud(self, painter, first, scale):
        text = None
        anchor_x = None
        anchor_y = None
        if isinstance(self._gesture, gestures.Bars) and self._gesture.values:
            values = dict(self._gesture.values)
            hit_id = self._gesture.hit.bar.identity if self._gesture.hit.bar is not None else None
            if len(values) == 1:
                timing = next(iter(values.values()))
                start, duration, easein, easeout = timing
                text = tr('drag_bar_hud', start=_fmt_num(start), dur=_fmt_num(duration),
                          ei=_fmt_num(easein), eo=_fmt_num(easeout))
                anchor_x = self._label_width + (start + duration / 2 - first) * scale
            else:
                initial_rows = dict(self._gesture.initial.rows)
                ref_key = hit_id if hit_id in values else next(iter(values))
                delta = values[ref_key][0] - initial_rows[ref_key[0]][ref_key[1]][0]
                sign = '+' if delta > 0 else ''
                text = tr('drag_bar_multi_hud', count=len(values), delta=f'{sign}{_fmt_num(delta)}')
                anchor_x = self._label_width + (values[ref_key][0] - first) * scale
            anchor_y = self._gesture.origin[1] - 38
        elif isinstance(self._gesture, gestures.Keys) and self._gesture.dragged:
            delta = self._gesture.delta
            sign = '+' if delta > 0 else ''
            text = tr('drag_key_hud', delta=f'{sign}{delta}')
            base_frame = self._gesture.hit.key[1] if self._gesture.hit.key is not None else 0
            anchor_x = self._label_width + (base_frame + delta - first) * scale
            anchor_y = self._gesture.origin[1] - 38
        if not text:
            return
        metrics = self.fontMetrics()
        width = metrics.horizontalAdvance(text) + 16
        box_height = 22
        left = min(max(self._label_width + 4, anchor_x - width / 2), self.width() - width - 4)
        top = max(self._ruler_top() + 34, anchor_y)
        box = QtCore.QRectF(left, top, width, box_height)
        painter.save()
        painter.setClipping(False)
        painter.setPen(QtGui.QPen(_COLORS['hud_border'], 1))
        painter.setBrush(_COLORS['hud_bg'])
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(_COLORS['hud_text'])
        painter.drawText(box, QtCore.Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def _ruler_top(self):
        return max(0, -self.y())

    def _paint_header_cell(self, painter, rect, section):
        editing_layer = (next((layer for layer in section.layers if layer.node_id == self._display.current_layer), None)
                         if self._display.current_layer is not None and self._layer_viewer is not None else None)
        painter.fillRect(rect, _COLORS['layer_edit_bg'] if editing_layer is not None else self.palette().alternateBase())
        painter.setPen(_COLORS['layer_edit_text'] if editing_layer is not None else self.palette().text().color())
        arrow = tr('collapsed_marker' if section.collapsed else 'expanded_marker')
        title = tr('layer_editing', name=editing_layer.name) if editing_layer is not None else section.name
        painter.drawText(QtCore.QRectF(rect.left() + 9, rect.top(), 16, rect.height()),
                         QtCore.Qt.AlignmentFlag.AlignVCenter, arrow)
        label_rect = QtCore.QRectF(rect.left() + 25, rect.top(), max(0, self._label_width - 102), rect.height())
        label = self.fontMetrics().elidedText(title, QtCore.Qt.TextElideMode.ElideRight, max(0, int(label_rect.width())))
        painter.drawText(label_rect, QtCore.Qt.AlignmentFlag.AlignVCenter, label)
        painter.setPen(self.palette().text().color())
        button = self._item_add_rect(rect)
        painter.setBrush(self.palette().button())
        painter.drawRoundedRect(button, 3, 3)
        painter.drawText(button, QtCore.Qt.AlignmentFlag.AlignCenter, tr('add_item'))

    def _paint_ruler(self, painter, first, scale):
        import hou
        top = self._ruler_top()
        painter.setClipping(False)
        painter.fillRect(QtCore.QRectF(0, top, self.width(), 32), self.palette().window())
        if self._display.sections:
            self._paint_header_cell(painter, QtCore.QRectF(0, top, self._label_width, 32), self._display.sections[0])
        painter.setPen(self.palette().mid().color())
        painter.drawLine(self._label_width, top, self._label_width, top + 32)
        painter.setPen(_COLORS['row_divider'])
        painter.drawLine(QtCore.QPointF(0, top + 31), QtCore.QPointF(self.width(), top + 31))
        painter.setClipRect(QtCore.QRectF(self._label_width, top, self.width() - self._label_width, 32))
        painter.setPen(self.palette().text().color())
        last = first + (self.width() - self._label_width) / scale
        required = max(1e-9, 50 / scale)
        unit = 10 ** math.floor(math.log10(required))
        step = next(factor * unit for factor in (1, 2, 5, 10) if factor * unit >= required)
        while True:
            width = max(self.fontMetrics().horizontalAdvance(f'{math.ceil(first / step) * step:.15g}'),
                        self.fontMetrics().horizontalAdvance(f'{math.floor(last / step) * step:.15g}')) + 6
            if step * scale >= width:
                break
            unit = 10 ** math.floor(math.log10(step * 1.01))
            step = next(factor * unit for factor in (2, 5, 10, 20) if factor * unit > step * 1.01)
        minor = step / 5
        tick = math.ceil(first / minor)
        end = math.floor(last / minor)
        current = hou.frame()
        current_x = self._label_width + (current - first) * scale
        current_label = f'{current:.15g}'
        current_width = self.fontMetrics().horizontalAdvance(current_label) + 6
        current_left = min(max(current_x + 3, self._label_width), self.width() - current_width)
        current_rect = QtCore.QRectF(current_left, top, current_width, 19)
        current_visible = self._label_width <= current_x <= self.width()
        range_labels = []
        for frame in (self._display.first, self._display.last):
            x = self._label_width + (frame - first) * scale
            if self._label_width <= x <= self.width():
                label = f'{frame:.15g}'
                label_width = self.fontMetrics().horizontalAdvance(label)
                left = min(max(x + 3, self._label_width), self.width() - label_width)
                range_labels.append((x, label, QtCore.QRectF(left, top, label_width, 19)))
        if current_visible and any(current_rect.intersects(rect) for _, _, rect in range_labels):
            current_rect.translate(0, 13)
        for index in range(tick, end + 1):
            frame = index * minor
            x = self._label_width + (frame - first) * scale
            major = index % 5 == 0
            painter.drawLine(QtCore.QPointF(x, top + (21 if major else 26)), QtCore.QPointF(x, top + 32))
            if major:
                label = f'{frame:.15g}'
                label_width = self.fontMetrics().horizontalAdvance(label)
                left = min(max(x + 3, self._label_width), self.width() - label_width)
                label_rect = QtCore.QRectF(left, top, label_width, 19)
                if not (current_visible and label_rect.intersects(current_rect)) and not any(label_rect.intersects(rect) for _, _, rect in range_labels):
                    painter.drawText(QtCore.QPointF(left, top + 17), label)
        painter.setPen(QtGui.QPen(QtGui.QColor(240, 190, 80), 2))
        for frame in hou.playbar.playbackRange():
            x = self._label_width + (frame - first) * scale
            painter.drawLine(QtCore.QPointF(x, top + 20), QtCore.QPointF(x, top + 32))
        painter.setPen(QtGui.QPen(QtGui.QColor(100, 190, 255), 2))
        for frame in (self._display.first, self._display.last):
            x = min(self.width() - 1, max(self._label_width, self._label_width + (frame - first) * scale))
            if first <= frame <= last:
                painter.drawLine(QtCore.QPointF(x, top + 19), QtCore.QPointF(x, top + 32))
        for _, label, rect in range_labels:
            painter.drawText(QtCore.QPointF(rect.left(), top + 17), label)
        painter.setPen(QtGui.QPen(QtGui.QColor(240, 100, 80), 2))
        painter.drawLine(QtCore.QPointF(current_x, top), QtCore.QPointF(current_x, top + 32))
        if current_visible:
            painter.fillRect(current_rect, QtGui.QColor(135, 48, 40))
            painter.setPen(QtGui.QColor(255, 255, 255))
            painter.drawText(current_rect, QtCore.Qt.AlignmentFlag.AlignCenter, current_label)

    def _gesture_layout(self):
        return self._plain_layout()[0]

    def _hit(self, point):
        return gestures.hit_test(self._gesture_layout(), (point.x(), point.y()))

    def _gesture_context(self, event=None):
        import hou
        layout = self._gesture_layout()
        rows, lookup = self._batch_rows()
        selected = frozenset(lookup[k] for k in self._selected_bars if k in lookup)
        keys = frozenset(self._selected_keys)
        if event is not None and event.kind == 'press':
            hit = gestures.hit_test(layout, event.position)
            if hit is not None and hit.key is not None and hit.key not in keys:
                keys = frozenset((hit.key,))
        snap_targets = []
        action_spans = []
        if event is not None and event.kind == 'press':
            try:
                snap_targets.append(float(hou.frame()))
                pb = getattr(hou, 'playbar', None)
                if pb is not None:
                    snap_targets.extend(float(v) for v in pb.playbackRange())
                    if hasattr(pb, 'bookmarks'):
                        for bm in pb.bookmarks():
                            snap_targets.append(float(bm.startFrame()))
            except Exception:
                pass
            for entry in layout.entries:
                if entry.kind != 'row':
                    continue
                for bar in entry.bars:
                    if bar.identity not in selected:
                        snap_targets.append(float(bar.start))
                        snap_targets.append(float(bar.start + bar.duration))
            for section in self._display.sections:
                spans_map = dict(section.row_spans)
                for row in section.rows:
                    span = spans_map.get(row.index, 0.0)
                    if span > 0:
                        action_spans.append((self._row_key(section, row), span))
        return gestures.Context(layout, QtWidgets.QApplication.startDragDistance(),
                                frozenset(lookup[k] for k in self._selected_bars if k in lookup),
                                frozenset(self._selected_keys), tuple(rows.items()), selected,
                                frozenset(layers.collision_deltas(keys))
                                if keys and event is not None and event.kind == 'press' else frozenset(),
                                self._view or (self._display.first, self._display.last),
                                hou.frame() if event is not None and event.kind == 'press'
                                and event.button == 'left' and event.position[1] < layout.ruler_top + 32
                                and event.position[0] >= layout.label_width else 0,
                                tuple(self._pick_order), self._display.current_layer, frozenset(self._selected_bars),
                                self._view is not None, tuple(dict.fromkeys(snap_targets)), self._snap_enabled,
                                tuple(action_spans))

    @staticmethod
    def _plain_event(kind, event):
        buttons = {QtCore.Qt.MouseButton.LeftButton: 'left', QtCore.Qt.MouseButton.RightButton: 'right',
                   QtCore.Qt.MouseButton.MiddleButton: 'middle'}
        modifiers = {QtCore.Qt.KeyboardModifier.ControlModifier: 'ctrl',
                     QtCore.Qt.KeyboardModifier.ShiftModifier: 'shift',
                     QtCore.Qt.KeyboardModifier.AltModifier: 'alt'}
        pos = event.position()
        return gestures.Event(kind, (pos.x(), pos.y()), buttons.get(event.button(), ''),
                              frozenset(name for flag, name in buttons.items() if event.buttons() & flag),
                              frozenset(name for flag, name in modifiers.items() if event.modifiers() & flag))

    @defer_while_cooking
    def _dispatch(self, event):
        previous = self._gesture
        context = self._gesture_context(event)
        self._last_layout = context.layout
        state, commands = gestures.transition(previous, event, context)
        self._gesture = state
        for command in commands:
            if self._gesture is not state:
                break
            self._execute_gesture(command, previous)

    def _execute_gesture(self, command, previous):
        import hou
        kind, args = command.kind, command.args
        if kind == 'retry_press':
            self._dispatch(args[0])
        elif kind == 'restore':
            context, = args
            self._scrub_timer.stop()
            self._scrub_x = None
            self._view = context.view if context.view_explicit else None
            self._label_width = context.layout.label_width
            self._display = replace(self._display, current_layer=context.current_layer)
            selection_changed = (self._selected_keys != context.keys or
                                 self._pick_order != list(context.pick_order))
            self._selected_bars = set(context.bar_selection)
            self._pick_order = list(context.pick_order)
            self._selected_keys = set(context.keys)
            if selection_changed:
                self.selectionChanged.emit()
            if isinstance(previous, gestures.Scrub):
                hou.setFrame(context.frame)
            self.setMinimumHeight(self._layout()[3])
            self.update()
        elif kind in ('select_keys', 'toggle_key', 'clear_keys', 'clear_selection'):
            if kind == 'toggle_key':
                self._set_selected_keys(self._selected_keys.symmetric_difference(args))
            else:
                if kind == 'clear_selection':
                    self._selected_bars.clear()
                    self._sync_selection()
                self._set_selected_keys(args[0] if kind == 'select_keys' else ())
        elif kind == 'select_bars':
            selected_ids, sync_viewport = args
            bar_keys = set()
            paths = []
            target_node = None
            for section in self._display.sections:
                for row in section.rows:
                    row_key = self._row_key(section, row)
                    for index in range(len(row.segments) or 1):
                        if (row_key, index) in selected_ids:
                            bar_keys.add(self._bar_key(section, row, index))
                            paths.extend(row.paths)
                            if target_node is None:
                                target_node = hou.node(section.path)
            self._set_selected_keys(())
            self._selected_bars = bar_keys
            self._sync_selection()
            if sync_viewport and target_node is not None and paths:
                self._restore_layer_viewer()
                model.select_row(target_node, None, paths=tuple(dict.fromkeys(paths)))
                self.refresh()
            else:
                self.update()
        elif kind == 'highlight_layer':
            self._display = replace(self._display, current_layer=args[0])
            self.update()
        elif kind == 'activate_layer':
            inner = layers.by_id(args[0])
            if inner is not None:
                self._activate_layer(inner)
                self.refresh()
        elif kind == 'add_key':
            layers.add_keyframe(layers.by_id(args[0]), args[1], args[2])
            self.refresh()
        elif kind in ('select_bar', 'toggle_bar', 'click_bar', 'select_row'):
            hit, = args
            section, row = hit.section, hit.row
            node = hou.node(section.path)
            self._restore_layer_viewer()
            self._internal_selection = True
            try:
                if kind != 'select_row':
                    self._set_selected_keys(())
                    key = self._bar_key(section, row, hit.segment)
                    if kind == 'toggle_bar':
                        paths = set(self._selected_paths(node))
                        if key in self._selected_bars:
                            self._selected_bars.remove(key)
                            paths.difference_update(row.paths)
                        else:
                            self._selected_bars.add(key)
                            paths.update(row.paths)
                        model.select_row(node, row.index, paths=tuple(sorted(paths)))
                    else:
                        if kind == 'click_bar' or key not in self._selected_bars or hit.part in ('easein', 'easeout'):
                            self._selected_bars = {key}
                        if len(self._selected_bars) == 1 or kind == 'click_bar':
                            model.select_row(node, row.index, paths=row.paths)
                else:
                    model.select_row(node, row.index, paths=row.paths)
                self.refresh()
            finally:
                self._internal_selection = False
        elif kind == 'preview_timing' or kind == 'preview_keys':
            self.update()
        elif kind == 'commit_timing':
            part, values = args
            rows, _ = self._batch_rows()
            if len(values) == 1:
                (key, index), (start, duration, easein, easeout) = next(iter(values.items()))
                section = next(s for s in self._display.sections if s.node_id == key[0])
                row = [r for r in section.rows if r.target == key[1]][key[2]]
                node = hou.nodeBySessionId(key[0])
                if part == 'body':
                    if row.segments:
                        model.move_segment(node, row.index, index, start)
                    else:
                        model.move(node, row.index, start)
                elif row.segments:
                    parms = {'ease_in': easein, 'ease_out': easeout}
                    if part in ('left', 'right'):
                        parms.update(start=start, duration=duration)
                    with hou.undos.group(tr('duration' if part in ('left', 'right') else 'ease')):
                        row_codec.write_segment(node, row.index, index, **parms)
                elif part in ('left', 'right'):
                    model.set_duration(node, row.index, duration, start=start, easein=easein, easeout=easeout)
                else:
                    model.set_ease(node, row.index, easein, easeout)
            else:
                with hou.undos.group(tr('move' if part == 'body' else 'duration')):
                    self._commit_batch(rows, values)
            self.refresh()
        elif kind == 'commit_keys':
            selected, delta = args
            layers.move_keyframes(selected, delta)
            self._set_selected_keys({(node, frame + delta) for node, frame in selected})
            self.refresh()
        elif kind == 'splitter':
            self._label_width = args[0]
            self.setMinimumHeight(self._layout()[3])
            self.update()
        elif kind == 'zoom':
            self._zoom(*args)
        elif kind == 'pan':
            dx, view = args
            offset = dx * (view[1] - view[0]) / max(1, self.width() - self._label_width)
            self._view = self._clamp_view(view[0] - offset, view[1] - offset)
            self.update()
        elif kind == 'pan_wheel':
            delta, view = args
            step = (view[1] - view[0]) * 0.1 * (-1 if delta > 0 else 1)
            self._view = self._clamp_view(view[0] + step, view[1] + step)
            self.update()
        elif kind in ('queue_frame', 'flush_frame'):
            frame, = args
            layout = self._gesture_layout()
            self._scrub(self._label_width + (frame - layout.first) * layout.scale)
            if kind == 'flush_frame':
                self._flush_scrub()
        elif kind == 'set_frame':
            hou.setFrame(args[0])
        elif kind == 'fit':
            self._fit()
        elif kind == 'menu':
            pos = QtCore.QPoint(*map(round, args[0]))
            self.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, pos, self.mapToGlobal(pos)))
        elif kind in ('group', 'row_fold', 'header', 'new_item', 'toggle_layer'):
            hit, = args
            section, row = hit.section, hit.row
            if kind == 'group':
                self._collapsed_rows.symmetric_difference_update(((section.node_id, row.path, None),))
                self.setMinimumHeight(self._layout()[3])
                self.update()
                return
            if kind not in ('toggle_layer', 'new_item'):
                self._restore_layer_viewer()
            node = hou.node(section.path)
            if kind == 'row_fold':
                self._collapsed_rows.symmetric_difference_update((self._row_key(section, row),))
            elif kind == 'header':
                model.set_collapsed(node, not section.collapsed)
            elif kind == 'toggle_layer':
                layers.toggle(layers.by_id(hit.layer))
            else:
                try:
                    model.add_row(node, self._selected_paths(node))
                except (ValueError, hou.Error) as error:
                    QtWidgets.QMessageBox.warning(self, tr('errors'), str(error))
            self.refresh()
    def _clamp_view(self, first, last):
        start, end = self._display.first, self._display.last
        span = min(last - first, end - start)
        first = max(start, min(first, end - span))
        return first, first + span

    def _zoom(self, x, factor, view=None):
        first, last = view or self._view or (self._display.first, self._display.last)
        width = max(1, self.width() - self._label_width)
        anchor = first + (x - self._label_width) * (last - first) / width
        span = max(0.01, min(1e9, (last - first) / factor))
        first = anchor - (x - self._label_width) * span / width
        self._view = self._clamp_view(first, first + span)
        self.update()

    def _fit(self):
        self._view = (self._display.first, self._display.last)
        self.update()

    def wheelEvent(self, event):
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            self._dispatch(gestures.Event('wheel', (event.position().x(), event.position().y()),
                                          modifiers=frozenset(('ctrl',)), delta=event.angleDelta().y()))
            event.accept()
        elif event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier:
            delta = event.angleDelta().y() or event.angleDelta().x()
            self._dispatch(gestures.Event('wheel', (event.position().x(), event.position().y()),
                                          modifiers=frozenset(('shift',)), delta=delta))
            event.accept()
        else:
            super().wheelEvent(event)

    def _is_playbar_key(self, event):
        import hou
        return hou.qt.resolveKeyEvent(event, ['h.playbar', 'h']) in {
            'h.play_fwd', 'h.play_bwd', 'h.next_frame', 'h.prev_frame',
            'h.next_key', 'h.prev_key', 'h.range_start', 'h.range_end',
            'h.playbar.next_bookmark', 'h.playbar.prev_bookmark'}

    def keyPressEvent(self, event):
        if self._selected_keys and event.key() in (QtCore.Qt.Key.Key_Delete, QtCore.Qt.Key.Key_Backspace):
            layers.delete_keyframes(self._selected_keys)
            self._set_selected_keys(())
            self.refresh()
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_Escape:
            self._dispatch(gestures.Event('escape'))
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_Home:
            self._dispatch(gestures.Event('home'))
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_F and event.modifiers() == QtCore.Qt.KeyboardModifier.NoModifier:
            self.frame_selected()
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_BracketLeft and event.modifiers() == QtCore.Qt.KeyboardModifier.NoModifier:
            self.align_selected('start')
            event.accept()
        elif event.key() == QtCore.Qt.Key.Key_BracketRight and event.modifiers() == QtCore.Qt.KeyboardModifier.NoModifier:
            self.align_selected('end')
            event.accept()
        elif (event.key() == QtCore.Qt.Key.Key_K and
              bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)):
            self.cut_selected_at_playhead()
            event.accept()
        else:
            if self._is_playbar_key(event):
                import hou
                # The Python panel's Qt parent chain does not reach Houdini's hotkey handler.
                QtWidgets.QApplication.sendEvent(hou.qt.mainWindow(), event)
            else:
                super().keyPressEvent(event)

    def _cancel_gesture(self, lost_position=None):
        self._scrub_timer.stop()
        self._scrub_x = None
        event = (gestures.Event('cancel') if lost_position is None else
                 gestures.Event('lost', (lost_position.x(), lost_position.y())))
        self._dispatch(event)
        self._band_end = None

    def mouseDoubleClickEvent(self, event):
        self._cancel_gesture()
        self._dispatch(self._plain_event('double', event))

    def _scrub(self, x):
        self._scrub_x = x
        if not self._scrub_timer.isActive():
            self._scrub_timer.start(0)

    @defer_while_cooking
    def _flush_scrub(self):
        import hou
        self._scrub_timer.stop()
        x, self._scrub_x = self._scrub_x, None
        if x is None:
            return
        _, first, scale, _ = self._layout()
        old = hou.frame()
        frame = round(first + (x - self._label_width) / scale)
        if frame == old:
            return
        hou.setFrame(frame)
        region = QtGui.QRegion(QtCore.QRect(self._label_width, self._ruler_top(),
                                           self.width() - self._label_width, 32))
        for value in (old, frame):
            pos = round(self._label_width + (value - first) * scale)
            region += QtGui.QRegion(QtCore.QRect(pos - 3, 0, 7, self.height()))
        self.repaint(region)
        hou.ui.postRedrawFence()

    def mousePressEvent(self, event):
        try:
            self._dispatch(self._plain_event('press', event))
        except Exception:
            self._cancel_gesture()
            raise

    def _activate_layer(self, inner):
        import hou
        self._scope_on_activation = None
        self._scope_after_edit = None
        if isinstance(inner, layers.Curve):
            layers.select(inner)
            self._bind_nodes()
        else:
            viewer = None
            if hou.isUIAvailable():
                viewer = (self._layer_viewer[0] if self._layer_viewer is not None else
                          hou.ui.paneTabOfType(hou.paneTabType.SceneViewer))
                if viewer is not None and self._layer_viewer is None:
                    self._layer_viewer = (viewer, viewer.pwd())
                    QtWidgets.QApplication.instance().installEventFilter(self)
            if viewer is None:
                layers.select(inner)
            else:
                layers.select(inner, viewer=viewer)
            self._bind_nodes()
        activation = (inner, object())
        self._scope_on_activation = activation
        QtCore.QTimer.singleShot(2000, lambda: self._clear_activation_scope(activation))

    def _clear_activation_scope(self, activation):
        if self._scope_on_activation is activation:
            self._scope_on_activation = None

    def _on_playbar_event(self, event, frame):
        # Live Houdini GUI reports playback-range edits through the playbar,
        # not through rfstart/rfend context-option callbacks.
        import hou
        if self._active and event == hou.playbarEvent.ChannelListChanged and self._scope_on_activation is not None:
            node = self._scope_on_activation[0]
            expected = {parm for name in layers.KINDS[layers.kind_of(node)]['parms'] for parm in node.parmTuple(name)}
            if not expected.issubset(hou.playbar.channelList().parms()):
                self._scope_on_activation = None
                QtCore.QTimer.singleShot(0, lambda: self._rescope_layer(node))
        if (self._active and event == hou.playbarEvent.ChannelListChanged and
                self._scope_after_edit is not None and not hou.playbar.channelList().parms()):
            node, self._scope_after_edit = self._scope_after_edit, None
            QtCore.QTimer.singleShot(0, lambda: self._rescope_layer(node))
        if self._active and event == hou.playbarEvent.FrameChanged:
            self._refresh_layer_frame()
            self.update()
        elif self._active and event in (hou.playbarEvent.PlaybackFrameRangeChanged,
                                      hou.playbarEvent.GlobalFrameRangeChanged):
            if not self._stage_range:
                self._refresh_range(fallback_only=True)
            self.update()

    @defer_while_cooking
    def _refresh_layer_frame(self):
        if not self._active or self._layer_viewer is None:
            return
        viewer = self._layer_viewer[0]
        node = viewer.currentNode()
        if (node is None or node.sessionId() != self._display.current_layer or
                viewer.currentState() != 'xform'):
            return
        if self._viewer_dragging:
            if QtWidgets.QApplication.mouseButtons():
                self._layer_frame_pending = True
                return
            self._viewer_dragging = False
            self._layer_frame_pending = False
        import hou
        with hou.undos.disabler():
            viewer.enterCurrentNodeState()

    def mouseMoveEvent(self, event):
        pos = (event.position().x(), event.position().y())
        self._band_end = pos
        self._dispatch(self._plain_event('move', event))
        layout = self._last_layout or self._gesture_layout()
        cursor_name = gestures.cursor_for(self._gesture, layout, pos)
        self.setCursor(_CURSORS[cursor_name])
        hover_y = None
        if isinstance(self._gesture, gestures.Idle):
            for entry in layout.entries:
                if entry.kind in ('row', 'layer') and entry.rect.contains(pos):
                    hover_y = entry.rect.y
                    break
        if hover_y != self._hover_y:
            self._hover_y = hover_y
            self.update()

    def mouseReleaseEvent(self, event):
        self._validate_drag()
        if isinstance(self._gesture, gestures.Bars):
            self.refresh()
        try:
            self._dispatch(self._plain_event('release', event))
        except Exception as error:
            self._cancel_gesture()
            traceback.print_exc()
            import hou
            if hou.isUIAvailable():
                hou.ui.setStatusMessage(str(error), severity=hou.severityType.Error)
        finally:
            self._band_end = None
            self.update()

    def contextMenuEvent(self, event):
        if event.reason() == QtGui.QContextMenuEvent.Reason.Mouse:
            event.accept()
            return
        self._context_menu(QtGui.QContextMenuEvent(event.reason(), event.pos(), event.globalPos(), event.modifiers()))

    @defer_while_cooking
    def _context_menu(self, event):
        global _clipboard, _timing_clipboard
        if not self._display.sections:
            return
        if (not (event.pos().y() < self._ruler_top() + 32 and event.pos().x() < self._label_width) and
                self._hit(event.pos()) is None and
                not any(kind == 'header' and rect.top() <= event.pos().y()
                        for kind, rect, _, _ in self._layout()[0])):
            return
        self._cancel_gesture()
        if event.pos().y() < self._ruler_top() + 32 and event.pos().x() < self._label_width:
            hit = gestures.Hit('header', section=self._display.sections[0]) if self._display.sections else None
        else:
            hit = self._hit(event.pos())
        if hit is None:
            headers = [entry for entry in self._layout()[0]
                       if entry[0] == 'header' and entry[1].top() <= event.pos().y()]
            if not headers:
                return
            part, section, row = 'background', headers[-1][2], None
        else:
            part, section, row = (hit.part if hit.kind == 'bar' else hit.kind), hit.section, hit.row
            if hit.kind in ('layer', 'toggle_layer'):
                row = next(layer for layer in section.layers if layer.node_id == hit.layer)
        if part == 'group' or (part == 'header' and event.pos().x() < self._label_width):
            import hou
            def descendants(values):
                for child in values:
                    yield child
                    if isinstance(child, model.RowGroup):
                        yield from descendants(child.children)
            values = tuple(descendants((row,) if part == 'group' else model.row_tree(section)))
            grouped = model.row_layers(section)
            fold_keys = []
            for child in values:
                if isinstance(child, model.RowGroup):
                    fold_keys.append((section.node_id, child.path, None))
                elif grouped.get(child.index):
                    fold_keys.append(self._row_key(section, child))
            all_collapsed = bool(fold_keys) and all(key in self._collapsed_rows for key in fold_keys)
            menu = QtWidgets.QMenu(self)
            select = menu.addAction(tr('select_children'))
            collapse = menu.addAction(tr('expand_all' if all_collapsed else 'collapse_all'))
            collapse_layers = menu.addAction(tr('collapse_layers'))
            chosen = menu.exec(event.globalPos())
            if chosen is select:
                paths = tuple(dict.fromkeys(path for child in values if isinstance(child, model.Row)
                                           for path in child.paths))
                self._restore_layer_viewer()
                model.select_row(hou.node(section.path), None, paths=paths)
                self.refresh()
            elif chosen is collapse and all_collapsed:
                for key in fold_keys:
                    self._collapsed_rows.discard(key)
                self.setMinimumHeight(self._layout()[3])
                self.update()
            elif chosen in (collapse, collapse_layers):
                for child in values:
                    if isinstance(child, model.RowGroup):
                        if chosen is collapse:
                            self._collapsed_rows.add((section.node_id, child.path, None))
                    else:
                        self._collapsed_rows.add(self._row_key(section, child))
                self.setMinimumHeight(self._layout()[3])
                self.update()
            return
        import hou
        node = hou.node(section.path)
        selected = self._selected_paths(node)
        layer_paths = selected
        if row is not None and part not in ('layer', 'toggle_layer'):
            selected_rows = [value for value in section.rows
                             if value.index in model.highlighted_rows(section, selected)]
            if len(set(selected)) > 1 and len(selected_rows) > 1 and row in selected_rows:
                layer_paths = tuple(dict.fromkeys(path for value in selected_rows for path in value.paths))
            else:
                layer_paths = row.paths
        layer_pattern = None
        if part not in ('layer', 'toggle_layer') and row is not None and layer_paths == row.paths:
            raw_target = row.target.strip()
            if raw_target and tuple(raw_target.split()) != row.paths:
                layer_pattern = raw_target
        if part not in ('layer', 'toggle_layer'):
            self._restore_layer_viewer()
        menu = QtWidgets.QMenu(self)
        menu.setToolTipsVisible(True)
        new_layer = menu.addAction(tr('new_layer'))
        new_layer.setEnabled(bool(layer_paths))
        new_curve = menu.addAction(tr('new_curve'))
        new_curve.setEnabled(bool(layer_paths))
        if part in ('layer', 'toggle_layer'):
            suffix = 'curve' if row.kind == 'curve' else 'layer'
            menu.addSeparator()
            copy_layer = menu.addAction(tr('copy'))
            rename_layer = menu.addAction(tr('rename_' + suffix))
            toggle_layer = menu.addAction(tr('toggle_' + suffix))
            remove_layer = menu.addAction(tr('remove_' + suffix))
            inner = layers.by_id(row.node_id)
            if row.kind == 'curve':
                menu.addSeparator()
                move_up = menu.addAction(tr('curve_up'))
                move_down = menu.addAction(tr('curve_down'))
                move_up.setEnabled(inner.index() > 1)
                move_down.setEnabled(inner.index() < node.evalParm('curves'))
            chosen = menu.exec(event.globalPos())
            try:
                if chosen is new_layer:
                    layers.add(node, layer_paths)
                elif chosen is new_curve:
                    layers.add_curve(node, layer_paths)
                elif chosen is copy_layer:
                    _clipboard = layers.copy(inner)
                elif chosen is remove_layer:
                    layers.remove(inner)
                elif chosen is toggle_layer:
                    layers.toggle(inner)
                elif row.kind == 'curve' and chosen in (move_up, move_down):
                    index = inner.index()
                    layers.reorder_curve(node, index, index + (-1 if chosen is move_up else 1))
                    if self._display.current_layer == row.node_id:
                        layers.scope(inner)
                elif chosen is rename_layer:
                    name, accepted = QtWidgets.QInputDialog.getText(
                        self, tr('rename_' + suffix), tr('layer_name'), text=row.name)
                    if accepted:
                        layers.rename(inner, name)
            except (ValueError, hou.Error) as error:
                QtWidgets.QMessageBox.warning(self, tr('errors'), str(error))
            self.refresh()
            return
        menu.addSeparator()
        paste_layer = menu.addAction(tr('paste_layer'))
        paste_curve = menu.addAction(tr('paste_curve'))
        paste_layer.setEnabled(row is not None and bool(layer_paths) and _clipboard is not None and _clipboard.kind == 'offset')
        paste_curve.setEnabled(row is not None and bool(layer_paths) and _clipboard is not None and _clipboard.kind == 'curve')
        copy_timing = menu.addAction(tr('copy_timing'))
        paste_timing = menu.addAction(tr('paste_timing'))
        copy_timing.setEnabled(row is not None and not row.segments)
        if row is not None and row.segments:
            copy_timing.setToolTip(tr('copy_timing_segmented_tip'))
        paste_timing.setEnabled((len(self._selected_bars) > 1 or row is not None) and _timing_clipboard is not None)
        menu.addSeparator()
        new = menu.addAction(tr('new_row'))
        delete = menu.addAction(tr('delete_row'))
        menu.addSeparator()
        reverse = menu.addAction(tr('reverse'))
        reset = menu.addAction(tr('reset_ease'))
        menu.addSeparator()
        segment_hit = row is not None and part in ('body', 'left', 'right', 'easein', 'easeout')
        segment_index = hit.segment if segment_hit else 0
        cut = menu.addAction(tr('cut_segment'))
        merge = menu.addAction(tr('merge_segment'))
        values = self._row_values(section, row, segment_index) if segment_hit else None
        batch_items = []
        if len(self._selected_bars) > 1:
            for sec in self._display.sections:
                for item in sec.rows:
                    for index in range(len(item.segments) or 1):
                        if self._bar_key(sec, item, index) in self._selected_bars:
                            batch_items.append((sec, item, index))
        cut_items = [(sec, item, index) for sec, item, index in batch_items
                     if (lambda v: v[0] < hou.frame() < v[0] + v[1])(
                         self._row_values(sec, item, index))]
        merge_items = [(sec, item, index) for sec, item, index in batch_items
                       if index + 1 < len(item.segments)]
        cut.setEnabled(bool(cut_items if batch_items else values and values[0] < hou.frame() < values[0] + values[1]))
        merge.setEnabled(bool(merge_items if batch_items else segment_hit and segment_index + 1 < len(row.segments)))
        new.setEnabled(bool(selected))
        delete.setEnabled(row is not None)
        batch_rows = list(dict.fromkeys((sec, item) for sec, item, _ in batch_items))
        for action in (reverse, reset):
            action.setEnabled(bool(batch_rows) or row is not None)
        chosen = menu.exec(event.globalPos())
        try:
            if chosen is new_layer:
                layers.add(node, layer_paths, pattern=layer_pattern)
            elif chosen is new_curve:
                layers.add_curve(node, layer_paths, pattern=layer_pattern)
            elif chosen is paste_layer or chosen is paste_curve:
                layers.paste(node, layer_paths, _clipboard)
            elif chosen is copy_timing:
                _timing_clipboard = dict(duration=row.duration, ease_in=row.ease_in, ease_out=row.ease_out,
                                         reverse=row.reverse, pre_hold=row.pre_hold, post_hold=row.post_hold,
                                         stagger=row.stagger)
            elif chosen is paste_timing and _timing_clipboard is not None:
                targets = batch_rows if len(batch_rows) > 1 else ((section, row),)
                with hou.undos.group(tr('paste_timing')):
                    for sec, item in targets:
                        target_node = hou.nodeBySessionId(sec.node_id)
                        payload = dict(_timing_clipboard)
                        if item.segments:
                            for key in ('duration', 'ease_in', 'ease_out'):
                                payload.pop(key, None)
                        if payload:
                            model.set_row_fields(target_node, item.index, **payload)
            elif chosen is new:
                model.add_row(node, selected)
            elif chosen is delete:
                model.delete_row(node, row.index)
            elif chosen is reverse:
                if len(batch_rows) > 1:
                    with hou.undos.group(tr('reverse')):
                        for sec, item in batch_rows:
                            model.toggle_reverse(hou.nodeBySessionId(sec.node_id), item.index)
                else:
                    target_sec, target_row = batch_rows[0] if batch_rows else (section, row)
                    model.toggle_reverse(hou.nodeBySessionId(target_sec.node_id), target_row.index)
            elif chosen is reset:
                if len(batch_rows) > 1:
                    with hou.undos.group(tr('reset_ease')):
                        for sec, item in batch_rows:
                            model.reset_ease(hou.nodeBySessionId(sec.node_id), item.index)
                else:
                    target_sec, target_row = batch_rows[0] if batch_rows else (section, row)
                    model.reset_ease(hou.nodeBySessionId(target_sec.node_id), target_row.index)
            elif chosen is cut:
                if batch_items:
                    with hou.undos.group(tr('duration')):
                        for sec, item, index in sorted(cut_items, key=lambda v: (v[0].node_id, v[1].index, -v[2])):
                            model.cut_segment(hou.nodeBySessionId(sec.node_id), item.index, index, hou.frame())
                    self._selected_bars.clear()
                else:
                    model.cut_segment(node, row.index, segment_index, hou.frame())
            elif chosen is merge:
                if batch_items:
                    with hou.undos.group(tr('duration')):
                        for sec, item, index in sorted(merge_items, key=lambda v: (v[0].node_id, v[1].index, -v[2])):
                            model.merge_segment(hou.nodeBySessionId(sec.node_id), item.index, index)
                    self._selected_bars.clear()
                else:
                    model.merge_segment(node, row.index, segment_index)
        except (ValueError, hou.Error) as error:
            QtWidgets.QMessageBox.warning(self, tr('errors'), str(error))
        self.refresh()

    def _restore_layer_viewer(self):
        self._scope_on_activation = None
        if isinstance(self._display.current_layer, tuple):
            self._display = replace(self._display, current_layer=None)
        if self._layer_viewer is None:
            return
        import hou
        viewer, pwd = self._layer_viewer
        self._layer_viewer = None
        self._viewer_dragging = False
        self._layer_frame_pending = False
        QtWidgets.QApplication.instance().removeEventFilter(self)
        self._scope_after_edit = None
        with hou.undos.disabler():
            try:
                viewer.setPwd(pwd)
            except hou.ObjectWasDeleted:
                pass

    def _detach_nodes(self):
        import hou
        for node, events in self._registrations:
            try:
                node.removeEventCallback(events, self._node_callback)
            except hou.ObjectWasDeleted:
                pass
        self._registrations.clear()

    def _bind_nodes(self):
        import hou
        target = self._target_node()
        nodes = ([target] + list(layers.nodes(target))
                 if target is not None and target.type().name() in row_codec.LAYER_TYPES else [])
        network = self._context_network()
        events = tuple(getattr(hou.nodeEventType, name) for name in
                       ('ParmTupleChanged', 'ParmTupleAnimated', 'ParmTupleChannelChanged', 'InputRewired', 'InputDataChanged',
                        'NameChanged', 'FlagChanged', 'AppearanceChanged', 'BeingDeleted'))
        layer_events = tuple(event for event in events if event not in
                             (hou.nodeEventType.InputDataChanged, hou.nodeEventType.AppearanceChanged))
        network_events = tuple(getattr(hou.nodeEventType, name) for name in
                               ('ChildCreated', 'ChildDeleted', 'ChildSwitched'))
        selection_events = (hou.nodeEventType.ChildSelectionChanged,)
        wanted = []
        for node in nodes:
            if layers.kind_of(node) is not None:
                types = layer_events
            elif node.childTypeCategory() == hou.lopNodeTypeCategory():
                types = events + network_events + (selection_events if node == network else ())
            else:
                types = events
            wanted.append((node, types))
        if network is not None and network not in nodes:
            wanted.append((network, network_events + selection_events + (hou.nodeEventType.BeingDeleted,)))
        owner = self._selection_owner()
        if owner is not None:
            wanted.append((owner, (hou.nodeEventType.SelectionChanged,)))
        if wanted != self._registrations:
            self._detach_nodes()
            for node, types in wanted:
                node.addEventCallback(types, self._node_callback)
                self._registrations.append((node, types))

    def _selection_owner(self):
        if self._layer_viewer is not None:
            return model.selection_network(self._layer_viewer[0].pwd())
        return model.selection_network(self._display_root() or self._target_node())

    def _current_layer(self, sections, selected):
        import hou
        current = self._layer_viewer[0].currentNode() if self._layer_viewer is not None else None
        current_layer = current.sessionId() if current is not None and layers.kind_of(current) is not None else None
        if isinstance(self._display.current_layer, tuple):
            current_layer = self._display.current_layer
        if (isinstance(self._gesture, (gestures.Keys, gestures.Band)) or
                isinstance(self._gesture, gestures.Pending) and self._gesture.action in ('layer', 'add_key')):
            current_layer = self._gesture.hit.layer
        elif current_layer is not None:
            all_layers = tuple(layer for section in sections for layer in section.layers)
            def resolved_paths(layer):
                from pxr import Sdf
                if all(Sdf.Path.IsValidPathString(path) for path in layer.paths):
                    return layer.paths
                inner = layers.by_id(layer.node_id)
                source = inner.parent().input(0) if isinstance(inner, layers.Curve) else inner.input(0)
                return (tuple(str(path) for path in hou.LopSelectionRule(
                    inner.evalParm('primpattern')).expandedPaths(lopnode=source)) if source is not None else ())
            active = next((layer for layer in all_layers if layer.node_id == current_layer), None)
            if active is not None and active.kind == 'curve' and not selected:
                return current_layer
            intersects = active is not None and any(
                selected_path == path or selected_path.startswith(path + '/') or path.startswith(selected_path + '/')
                for selected_path in selected for path in active.paths)
            if selected and active is not None and not intersects:
                intersects = any(selected_path == path or selected_path.startswith(path + '/') or
                                 path.startswith(selected_path + '/')
                                 for selected_path in selected for path in resolved_paths(active))
            if not intersects:
                matches = []
                if selected:
                    for layer in all_layers:
                        paths = resolved_paths(layer)
                        if all(any(selected_path == path or selected_path.startswith(path + '/')
                                   for path in paths) for selected_path in selected):
                            matches.append(layer)
                if len(matches) == 1:
                    current_layer = matches[0].node_id
                else:
                    current_layer = None
        return current_layer

    @defer_while_cooking
    def _sync_layer_viewer(self):
        if self._layer_viewer is not None:
            import hou
            viewer = self._layer_viewer[0]
            selected = tuple(viewer.currentSceneGraphSelection())
            target = self._current_layer(self._display.sections, selected)
            current = viewer.currentNode()
            if target is not None and not isinstance(target, tuple) and (current is None or target != current.sessionId()):
                self._syncing_layer = True
                try:
                    layers.select(layers.by_id(target), viewer=viewer)
                    viewer.setCurrentSceneGraphSelection(selected)
                finally:
                    self._syncing_layer = False

    @defer_while_cooking
    def refresh(self):
        import hou
        if self._disposed or not self._active:
            return
        self._queued = False
        self._keys_only = False
        self._reading = True
        previous_display = self._display
        previous_keys, previous_ranges = self._layer_keys, self._layer_ranges
        previous_view, previous_stage_range = self._view, self._stage_range
        try:
            self._validate_drag()
            target = self._target_node()
            if target is not None:
                identity = target.sessionId()
                if any('Infinite recursion in evaluation' in error for error in target.errors()):
                    if identity not in self._recursion_retried:
                        self._recursion_retried.add(identity)
                        QtCore.QTimer.singleShot(0, lambda: self._retry_recursion(identity))
                else:
                    self._recursion_retried.discard(identity)
            sections = model.collect(target, upstream=False) if target is not None else ()
            owner = self._selection_owner()
            selected = (tuple(self._layer_viewer[0].currentSceneGraphSelection()) if self._layer_viewer is not None
                        else tuple(owner.selection()) if owner is not None else ())
            current_layer = self._current_layer(sections, selected)
            live_ids = {layer.node_id for section in sections for layer in section.layers}
            self._layer_keys = {node_id: keys for node_id, keys in self._layer_keys.items() if node_id in live_ids}
            self._layer_ranges = {}
            for section in sections:
                from .output_range import effective_range
                output_range = effective_range(hou.nodeBySessionId(section.node_id))
                for layer in section.layers:
                    if layer.node_id not in self._layer_keys:
                        self._layer_keys[layer.node_id] = layers.keyframes(layers.by_id(layer.node_id), layer.kind)
                    intervals = () if layer.kind == 'curve' else model.layer_intervals(section, layer)
                    self._layer_ranges[layer.node_id] = (intervals, output_range)
            self._display = DisplaySnapshot(sections, selected, current_layer=current_layer)
            valid = {self._bar_key(section, row, i) for section in sections for row in section.rows
                     for i in range(len(row.segments) or 1)}
            self._selected_bars.intersection_update(valid)
            self._prune_key_selection()
            self._sync_selection()
            if isinstance(self._gesture, gestures.Bars) or isinstance(self._gesture, gestures.Pending) and self._gesture.action == 'bar':
                self._dispatch(gestures.Event('refresh'))
            self._refresh_range()
            if self._refresh_error:
                self._notice.hide()
            _, _, _, height = self._layout()
            self.setMinimumHeight(height)
        except Exception as error:
            self._display = previous_display
            self._layer_keys, self._layer_ranges = previous_keys, previous_ranges
            self._view, self._stage_range = previous_view, previous_stage_range
            traceback.print_exc()
            self._notice.setText(tr('refresh_failed', error=str(error).splitlines()[0][:160] if str(error) else type(error).__name__))
            self._notice.show()
            self._notice.setGeometry(12, 32, max(1, self.width() - 24),
                                     self._notice.heightForWidth(max(1, self.width() - 24)))
            self._refresh_error = True
        else:
            self._refresh_error = False
        finally:
            self._reading = False
        if (not self._internal_selection and isinstance(self._gesture, gestures.Idle)
                and self._display.selected != previous_display.selected):
            self._scroll_to_selected()
        self.displayChanged.emit()
        self.update()

    @defer_while_cooking
    def _retry_recursion(self, identity):
        import hou
        node = hou.nodeBySessionId(identity)
        if not self._active or node is None or self._target_node() != node:
            self._recursion_retried.discard(identity)
            return
        if any('Infinite recursion in evaluation' in error for error in node.errors()):
            try:
                node.cook(force=True)
            except hou.Error as error:
                traceback.print_exception(error)
            self._queue_refresh()

    def _refresh_range(self, fallback_only=False):
        from .output_range import FALLBACK_RANGE, has_valid_stage_range, stage_frame_range
        node = self._target_node()
        if (node is not None and hasattr(node, 'parm')
                and node.parm('outputrangemode') is not None
                and node.evalParm('outputrangemode') == 1):
            self._stage_range = True
            first, last = (float(v) for v in node.evalParmTuple('outputrange'))
        else:
            stage = None
            if not fallback_only and node is not None and hasattr(node, 'stage'):
                stage = node.stage()
                if not has_valid_stage_range(stage):
                    source = node.input(0) if hasattr(node, 'input') else None
                    stage = source.stage() if source is not None else None
            self._stage_range = has_valid_stage_range(stage)
            if self._stage_range:
                first, last = stage_frame_range(stage)
            else:
                first, last = float(FALLBACK_RANGE[0]), float(FALLBACK_RANGE[1])
        self._display = replace(self._display, first=first, last=last)
        if self._view is not None:
            self._view = self._clamp_view(*self._view)

    def _on_range_event(self, option):
        if self._active and option in ('rfstart', 'rfend', 'fstart', 'fend'):
            if not self._stage_range:
                self._refresh_range(fallback_only=True)
            self.update()

    def _on_node_event(self, event_type, **kwargs):
        import hou
        if event_type in (hou.nodeEventType.BeingDeleted, hou.nodeEventType.ChildDeleted):
            node = kwargs['child_node'] if event_type == hou.nodeEventType.ChildDeleted else kwargs['node']
            for registered, events in self._registrations:
                if registered == node:
                    node.removeEventCallback(events, self._node_callback)
            self._registrations = [(registered, events) for registered, events in self._registrations
                                   if registered != node]
            if self._root == node:
                self._root = None
                self._context = node.parent()
            elif self._context == node:
                self._context = node.parent()
            if self._layer_viewer is not None and (self._layer_viewer[0].pwd() == node or
                                                  self._display.current_layer == node.sessionId()):
                self._restore_layer_viewer()
            self._layer_keys.pop(node.sessionId(), None)
            self._queue_refresh()
            return
        if self._reading or self._syncing_layer:
            return
        if event_type == hou.nodeEventType.SelectionChanged:
            self._sync_layer_viewer()
        if event_type in (hou.nodeEventType.ParmTupleChanged, hou.nodeEventType.ParmTupleAnimated,
                          hou.nodeEventType.ParmTupleChannelChanged):
            node = kwargs['node']
            parm = kwargs.get('parm_tuple')
            if node.type().name() in row_codec.LAYER_TYPES:
                self._layer_keys = {key: value for key, value in self._layer_keys.items()
                                    if not (isinstance(key, tuple) and key[1] == node.sessionId())}
                active = self._display.current_layer
                if isinstance(active, tuple) and active[1] == node.sessionId():
                    curve = layers.by_id(active)
                    if curve is not None and (parm is None or parm.name() == curve.parmTuple('mmv2frame').name()):
                        self._scope_after_edit = curve
                    if curve is not None and parm is not None and parm.name().startswith('curveid'):
                        QtCore.QTimer.singleShot(0, lambda: self._rescope_layer(curve))
            if layers.kind_of(node) is not None:
                self._layer_keys.pop(node.sessionId(), None)
                if parm is None or parm.name() != 'primpattern':
                    # Layer edits also dirty the hosts' input data; drop that batch.
                    self._layer_edit = True
                    self._queue_refresh(keys_only=True)
                    if self._layer_viewer is not None and self._layer_viewer[0].currentNode() == node:
                        self._scope_after_edit = node
                    return
        if event_type == hou.nodeEventType.InputDataChanged:
            if not getattr(self, '_input_pending', False):
                self._input_pending = True
                self._layer_edit = False
                QtCore.QTimer.singleShot(0, self._flush_input)
            return
        self._queue_refresh()

    @defer_while_cooking
    def _rescope_layer(self, node):
        if self._active and (isinstance(node, layers.Curve) and self._display.current_layer == node.sessionId()
                             or not isinstance(self._display.current_layer, tuple) and
                             self._layer_viewer is not None and self._layer_viewer[0].currentNode() == node):
            import hou
            with hou.undos.disabler():
                layers.scope(node)

    def _flush_input(self):
        self._input_pending = False
        layer_edit, self._layer_edit = getattr(self, '_layer_edit', False), False
        if not layer_edit:
            self._queue_refresh()

    @defer_while_cooking
    def _run_queued_refresh(self):
        if not self._queued or not self._active:
            return
        if not self._keys_only:
            self._bind_nodes()
            self.refresh()
            return
        import hou
        self._queued = False
        self._keys_only = False
        for section in self._display.sections:
            for layer in section.layers:
                if layer.node_id not in self._layer_keys:
                    self._layer_keys[layer.node_id] = layers.keyframes(layers.by_id(layer.node_id), layer.kind)
        self._prune_key_selection()
        self.update()

    def _queue_refresh(self, *, keys_only=False):
        keys_only = keys_only and not self._refresh_error
        if not self._active:
            return
        if self._queued:
            self._keys_only = self._keys_only and keys_only
        else:
            self._queued = True
            self._keys_only = keys_only
            QtCore.QTimer.singleShot(0, self._run_queued_refresh)

    def _validate_drag(self):
        if not (isinstance(self._gesture, gestures.Bars) or
                isinstance(self._gesture, gestures.Pending) and self._gesture.action == 'bar'):
            return
        import hou
        for key, index in self._gesture.selected:
            node = hou.nodeBySessionId(key[0])
            if node is None:
                self._cancel_drag()
                return
            targets = tuple(row_codec.read_field(node, i, 'target') for i in range(1, node.evalParm('rows') + 1))
            original = dict(self._gesture.initial.rows)
            count = sum(k[0] == key[0] and k[1] == key[1] for k in original)
            if targets.count(key[1]) != count or key[2] >= count:
                self._cancel_drag()
                return
            row = [i for i, target in enumerate(targets, 1) if target == key[1]][key[2]]
            count = row_codec.read_field(node, row, 'segments')
            entry = next(e for e in self._gesture.initial.layout.entries if e.kind == 'row'
                         and self._row_key(e.section, e.row) == key)
            if count != len(entry.row.segments) or (count and index >= count):
                self._cancel_drag()
                return

    def _cancel_drag(self):
        self._cancel_gesture()
        self._notice.setText(tr('drag_cancelled'))
        self._notice.show()
        self.update()

    def _on_hip_event(self, event_type):
        import hou
        if event_type in (hou.hipFileEventType.BeforeClear, hou.hipFileEventType.BeforeLoad):
            self._cancel_gesture()
            self._restore_layer_viewer()
            self._collapsed_rows.clear()
            self._selected_bars.clear()
            self._set_selected_keys(())
            self._sync_selection()
            self._detach_nodes()
            self._layer_keys.clear()
            self._context = None
            self._root = None
        elif event_type in (hou.hipFileEventType.AfterClear, hou.hipFileEventType.AfterLoad):
            self._bind_nodes()
            self.refresh()

    def activate(self):
        if self._active or self._disposed:
            return
        import hou
        self._active = True
        hou.hipFile.addEventCallback(self._hip_callback)
        hou.addContextOptionChangeCallback(self._range_callback)
        try:
            hou.playbar.addEventCallback(self._playbar_callback)
        except hou.NotAvailable:
            pass
        self._bind_nodes()
        self.refresh()

    def deactivate(self):
        self._cancel_gesture()
        if not self._active:
            return
        import hou
        self._restore_layer_viewer()
        self._active = False
        self._queued = False
        self._keys_only = False
        self._detach_nodes()
        self._layer_keys.clear()
        hou.hipFile.removeEventCallback(self._hip_callback)
        hou.removeContextOptionChangeCallback(self._range_callback)
        try:
            hou.playbar.removeEventCallback(self._playbar_callback)
        except hou.NotAvailable:
            pass

    def dispose(self):
        self.deactivate()
        self._disposed = True

    def closeEvent(self, event):
        self.dispose()
        super().closeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._label_width = min(self._label_width, max(120, self.width() - 160))
        if self._active:
            self.setMinimumHeight(self._layout()[3])
            self.update()
