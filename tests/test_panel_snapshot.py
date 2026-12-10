"""Standalone Qt checks with simulated HOM boundaries, not Houdini GUI evidence."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

from PySide6 import QtCore, QtGui, QtTest, QtWidgets

from motion_mixer_v2 import timeline_model as model
from motion_mixer_v2.layers import Layer
from motion_mixer_v2.timeline_panel import DisplaySnapshot, PlaybarKeyFilter, TimelinePanel


class PanelSnapshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.rows = tuple(model.Row((path,), 1, 24, index=i, target=path)
                          for i, path in enumerate(('/A', '/B'), 1))
        self.layers = (Layer('A', '/host/a', 11, ('/A',), False, ()),
                       Layer('B', '/host/b', 12, ('/B',), False, ()),
                       Layer('Batch', '/host/batch', 13, ('/A', '/B'), False, ('warning',)))
        self.section = model.Section('host', '/host', False, (), (), self.rows, 1, self.layers)
        with patch.object(TimelinePanel, 'activate'):
            self.panel = TimelinePanel()
        self.addCleanup(self.panel.close)
        self.panel.resize(900, 500)
        self.panel._display = DisplaySnapshot((self.section,), first=1, last=50)
        self.panel.show()
        self.app.processEvents()

    def test_playbar_key_is_forwarded_and_escape_stays_local(self):
        scroll = QtWidgets.QScrollArea()
        self.addCleanup(scroll.close)
        panel_filter = PlaybarKeyFilter(scroll, self.panel)
        scroll._playbar_key_filter = panel_filter
        self.addCleanup(lambda: [widget.removeEventFilter(panel_filter) for widget in panel_filter.widgets])
        main = QtWidgets.QWidget()
        self.addCleanup(main.close)
        right = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_Right,
                                QtCore.Qt.KeyboardModifier.NoModifier)
        escape = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_Escape,
                                 QtCore.Qt.KeyboardModifier.NoModifier)
        with patch.object(QtWidgets.QApplication, 'focusWidget', return_value=self.panel), \
             patch.object(self.panel, '_is_playbar_key', return_value=True), \
             patch.dict(sys.modules, hou=SimpleNamespace(qt=SimpleNamespace(mainWindow=lambda: main))), \
             patch.object(QtWidgets.QApplication, 'sendEvent') as send:
            self.assertTrue(panel_filter.eventFilter(self.panel, right))
            send.assert_called_once_with(main, right)
            send.reset_mock()
            self.assertFalse(panel_filter.eventFilter(self.panel, escape))
            send.assert_not_called()

    def test_navigation_zoom_pan_fit_and_context_click(self):
        panel = self.panel
        anchor = QtCore.QPoint(400, 100)
        before = panel._layout()
        anchor_frame = before[1] + (anchor.x() - panel.LABEL_WIDTH) / before[2]
        with patch.object(panel, 'contextMenuEvent') as menu:
            QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.RightButton, pos=anchor)
            self.assertEqual(menu.call_count, 1)
            QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.RightButton, pos=anchor)
            QtTest.QTest.mouseMove(panel, QtCore.QPoint(500, 100))
            QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.RightButton, pos=QtCore.QPoint(500, 100))
            self.assertEqual(menu.call_count, 1)
            QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.RightButton, pos=anchor)
            QtTest.QTest.mouseMove(panel, QtCore.QPoint(500, 100))
            QtTest.QTest.mouseMove(panel, anchor)
            QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.RightButton, pos=anchor)
            self.assertEqual(menu.call_count, 1)
            QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.RightButton, pos=anchor)
            QtTest.QTest.mouseMove(panel, QtCore.QPoint(500, 100))
            QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.RightButton, pos=QtCore.QPoint(500, 100))
        after = panel._layout()
        self.assertGreater(after[2], before[2])
        self.assertAlmostEqual(anchor_frame, after[1] + (anchor.x() - panel.LABEL_WIDTH) / after[2])
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.MiddleButton, pos=anchor)
        QtTest.QTest.mouseMove(panel, QtCore.QPoint(450, 100))
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.MiddleButton, pos=QtCore.QPoint(450, 100))
        self.assertLess(panel._layout()[1], after[1])
        wheel = QtGui.QWheelEvent(QtCore.QPointF(anchor), QtCore.QPointF(anchor), QtCore.QPoint(),
                                  QtCore.QPoint(0, 120), QtCore.Qt.MouseButton.NoButton,
                                  QtCore.Qt.KeyboardModifier.ControlModifier, QtCore.Qt.ScrollPhase.NoScrollPhase, False)
        scale = panel._layout()[2]
        self.app.sendEvent(panel, wheel)
        self.assertGreater(panel._layout()[2], scale)
        panel._display = replace(panel._display, first=10, last=90)
        fake_hou = SimpleNamespace(playbar=SimpleNamespace(frameRange=lambda: (10, 90)))
        with patch.dict(sys.modules, hou=fake_hou):
            QtTest.QTest.keyClick(panel, QtCore.Qt.Key.Key_Home)
            self.assertEqual(panel._view, (10, 90))
            panel._view = (1, 20)
            QtTest.QTest.mouseDClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(300, 10))
            self.assertEqual(panel._view, (10, 90))

    def test_context_menu_mouse_event_order_and_right_drag(self):
        panel = self.panel
        right = QtCore.Qt.MouseButton.RightButton
        point = QtCore.QPoint(100, round(next(rect for kind, rect, _, _ in panel._layout()[0]
                                              if kind == 'row').center().y()))
        def mouse_context():
            event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Mouse,
                                            point, panel.mapToGlobal(point))
            self.app.sendEvent(panel, event)
            self.assertTrue(event.isAccepted())

        fake_hou = SimpleNamespace(node=lambda path: None, nodeBySessionId=lambda node_id: None,
                                   frame=lambda: 1, getenv=lambda key: None, isUIAvailable=lambda: False,
                                   playbar=SimpleNamespace(playbackRange=lambda: (1, 50)),
                                   Error=Exception)
        opened = []
        def close_menu():
            popup = QtWidgets.QApplication.activePopupWidget()
            if popup is not None:
                opened.append(popup)
                popup.close()

        with patch.dict(sys.modules, hou=fake_hou), \
                patch.object(panel, '_selected_paths', return_value=()), \
                patch.object(panel, 'refresh'):
            for before_release in (True, False):
                for _ in range(10):
                    QtTest.QTest.mousePress(panel, right, pos=point)
                    if before_release:
                        mouse_context()
                    QtCore.QTimer.singleShot(0, close_menu)
                    QtTest.QTest.mouseRelease(panel, right, pos=point)
                    self.app.processEvents()
                    if not before_release:
                        mouse_context()
                self.assertEqual(len(opened), 10 if before_release else 20)
            before = panel._view
            QtTest.QTest.mousePress(panel, right, pos=point)
            mouse_context()
            QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(100, 0))
            QtTest.QTest.mouseRelease(panel, right, pos=point + QtCore.QPoint(100, 0))
            self.assertEqual(len(opened), 20)
            self.assertNotEqual(panel._view, before)

    def test_splitter_clips_hits_and_stays_fixed_during_navigation(self):
        panel = self.panel
        QtTest.QTest.mouseMove(panel, QtCore.QPoint(220, 40))
        self.assertEqual(panel.cursor().shape(), QtCore.Qt.CursorShape.SplitHCursor)
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(220, 40))
        QtTest.QTest.mouseMove(panel, QtCore.QPoint(350, 40))
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(350, 40))
        self.assertEqual(panel._label_width, 350)
        panel._zoom(500, 2)
        self.assertEqual(panel._label_width, 350)
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.MiddleButton, pos=QtCore.QPoint(500, 100))
        QtTest.QTest.mouseMove(panel, QtCore.QPoint(450, 100))
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.MiddleButton, pos=QtCore.QPoint(450, 100))
        self.assertEqual(panel._label_width, 350)
        panel._view = (10, 50)
        rect = next(rect for kind, rect, _, _ in panel._layout()[0] if kind == 'row')
        hit = panel._hit(QtCore.QPointF(349, rect.top() + 15))
        self.assertEqual(hit.kind, 'background')
        fake_hou = SimpleNamespace(frame=lambda: 1, getenv=lambda key: None,
                                   playbar=SimpleNamespace(playbackRange=lambda: (1, 50)))
        with patch.dict(sys.modules, hou=fake_hou):
            first_image = panel.grab().toImage()
            panel._view = (1, 50)
            second_image = panel.grab().toImage()
        region = QtCore.QRect(0, int(rect.top()), 349, int(rect.height()))
        self.assertEqual(first_image.copy(region), second_image.copy(region))
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(350, 40))
        QtTest.QTest.mouseMove(panel, QtCore.QPoint(10, 40))
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(10, 40))
        self.assertEqual(panel._label_width, 120)
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(120, 40))
        QtTest.QTest.mouseMove(panel, QtCore.QPoint(890, 40))
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(890, 40))
        self.assertEqual(panel._label_width, panel.width() - 160)

    def test_clip_scaling_keeps_ease_ratio_and_pivot(self):
        rows = {'row': ((10, 20, 4, 6),)}
        selected = {('row', 0)}
        for part, delta, expected in (('right', 10, (10, 30, 6, 9)),
                                      ('left', 10, (20, 10, 2, 3)),
                                      ('left', 100, (29, 1, 0, 0))):
            self.assertEqual(model.batch_timing(rows, selected, part, delta)[('row', 0)], expected)
        rows = {'row': ((10, 0, 4, 6),)}
        self.assertEqual(model.batch_timing(rows, selected, 'right', 5)[('row', 0)], (10, 5, 0, 0))

    def test_shift_middle_drag_scales_about_far_end(self):
        row = replace(self.rows[0], start=1, duration=24, ease_in=4, ease_out=6)
        self.panel._display = replace(self.panel._display, sections=(replace(self.section, rows=(row,)),))
        _, rect, section, _ = next(entry for entry in self.panel._layout()[0] if entry[0] == 'row')
        first, scale = self.panel._layout()[1:3]
        bar = self.panel._bar(rect, first, scale, (row.start, row.duration, row.ease_in, row.ease_out))[0]
        node = object()
        fake_hou = SimpleNamespace(nodeBySessionId=lambda node_id: node)
        with patch.dict(sys.modules, hou=fake_hou), patch.object(self.panel, '_validate_drag'), \
                patch.object(self.panel, 'refresh'), patch.object(model, 'set_duration') as commit:
            for fraction, expected in ((.75, (1, 36, 6, 9)), (.25, (13, 12, 2, 3))):
                press = QtCore.QPoint(round(bar.left() + bar.width() * fraction), round(bar.center().y()))
                end = press + QtCore.QPoint(round(12 * scale), 0)
                QtTest.QTest.mousePress(self.panel, QtCore.Qt.MouseButton.MiddleButton,
                                        QtCore.Qt.KeyboardModifier.ShiftModifier, press)
                QtTest.QTest.mouseMove(self.panel, end)
                self.assertFalse(commit.called)
                QtTest.QTest.mouseRelease(self.panel, QtCore.Qt.MouseButton.MiddleButton,
                                          QtCore.Qt.KeyboardModifier.ShiftModifier, end)
                start, duration, easein, easeout = expected
                commit.assert_called_once_with(node, 1, duration, start=start, easein=easein, easeout=easeout)
                commit.reset_mock()

    def test_segment_hit_gap_and_gestures(self):
        from motion_mixer_v2.retime import Segment
        segments = (Segment(1, 10, 0, .5, 2, 0), Segment(16, 10, .5, 1, 0, 2))
        row = replace(self.rows[0], segments=segments)
        section = replace(self.section, rows=(row,), layers=())
        self.panel._display = replace(self.panel._display, sections=(section,))
        _, rect, _, _ = next(entry for entry in self.panel._layout()[0] if entry[0] == 'row')
        first, scale = self.panel._layout()[1:3]
        def point(frame):
            return QtCore.QPoint(round(self.panel.LABEL_WIDTH + (frame - first) * scale), round(rect.top() + 23))
        self.assertEqual(self.panel._hit(point(13)).kind, 'background')
        self.assertEqual(self.panel._hit(point(20)).part, 'body')
        self.assertEqual(self.panel._hit(point(20)).segment, 1)
        node = SimpleNamespace(sessionId=lambda: 1, evalParm=lambda name: 2, setParms=lambda values: None)
        fake_hou = SimpleNamespace(node=lambda path: node, nodeBySessionId=lambda node_id: node,
                                   getenv=lambda key: None, undos=SimpleNamespace(group=lambda label: nullcontext()))
        with patch.dict(sys.modules, hou=fake_hou), patch.object(self.panel, '_validate_drag'), \
                patch.object(self.panel, 'refresh'), patch.object(model, 'select_row'), \
                patch.object(model, 'move_segment') as move, patch.object(node, 'setParms') as stretch:
            start, end = point(20), point(23)
            QtTest.QTest.mousePress(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=start)
            QtTest.QTest.mouseMove(self.panel, end)
            QtTest.QTest.mouseRelease(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=end)
            move.assert_called_once_with(node, 1, 1, 19)
            start, end = point(23), point(26)
            QtTest.QTest.mousePress(self.panel, QtCore.Qt.MouseButton.MiddleButton,
                                    QtCore.Qt.KeyboardModifier.ShiftModifier, start)
            QtTest.QTest.mouseMove(self.panel, end)
            QtTest.QTest.mouseRelease(self.panel, QtCore.Qt.MouseButton.MiddleButton,
                                      QtCore.Qt.KeyboardModifier.ShiftModifier, end)
            stretch.assert_called_once_with({'segstart1_2': 16, 'segduration1_2': 13,
                                             'segeasein1_2': 0, 'segeaseout1_2': 3})

    def test_multi_selection_and_batch_mouse_gestures(self):
        section = replace(self.section, layers=())
        self.panel._display = replace(self.panel._display, sections=(section,))
        rects = [rect for kind, rect, _, _ in self.panel._layout()[0] if kind == 'row']
        first, scale = self.panel._layout()[1:3]
        def point(row, frame):
            return QtCore.QPoint(round(self.panel.LABEL_WIDTH + (frame - first) * scale),
                                 round(rects[row].top() + 23))
        writes, paths = [], []
        paths_sink = paths
        node = SimpleNamespace(sessionId=lambda: 1, setParms=lambda values: writes.append(values))
        fake_hou = SimpleNamespace(node=lambda path: node, nodeBySessionId=lambda node_id: node,
                                   getenv=lambda key: None, undos=SimpleNamespace(group=lambda label: nullcontext()))
        with patch.dict(sys.modules, hou=fake_hou), patch.object(self.panel, 'refresh'), \
                patch.object(self.panel, '_selected_paths', side_effect=lambda node: paths), \
                patch.object(model, 'select_row', side_effect=lambda node, row, paths: paths_sink.__setitem__(slice(None), paths)), \
                patch.object(self.panel, '_validate_drag'):
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 12))
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton,
                                    QtCore.Qt.KeyboardModifier.ControlModifier, point(1, 12))
            self.assertEqual(len(self.panel._selected_bars), 2)
            self.assertEqual(set(paths), {'/A', '/B'})
            start, end = point(0, 12), point(0, 16)
            QtTest.QTest.mousePress(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=start)
            QtTest.QTest.mouseMove(self.panel, end)
            self.assertEqual(writes, [])
            QtTest.QTest.mouseRelease(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=end)
            self.assertEqual({next(iter(write)) for write in writes}, {'start1', 'start2'})
            self.assertTrue(all(next(iter(write.values())) == 5 for write in writes))
            writes.clear()
            QtTest.QTest.mousePress(self.panel, QtCore.Qt.MouseButton.MiddleButton,
                                    QtCore.Qt.KeyboardModifier.ShiftModifier, point(0, 20))
            QtTest.QTest.mouseMove(self.panel, point(0, 24))
            preview = list(dict(self.panel._gesture.values).values())
            self.assertTrue(all(all(value == round(value) for value in values) for values in preview))
            QtTest.QTest.mouseRelease(self.panel, QtCore.Qt.MouseButton.MiddleButton,
                                      QtCore.Qt.KeyboardModifier.ShiftModifier, point(0, 24))
            self.assertEqual(len(writes), 2)
            self.assertEqual(sorted(value for write in writes for name, value in write.items()
                                    if name.startswith('duration')),
                             sorted(values[1] for values in preview))
            self.assertTrue(all(next(iter(write.values())) > 24 for write in writes))
            writes.clear()
            QtTest.QTest.mousePress(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 25))
            QtTest.QTest.mouseMove(self.panel, point(0, 29))
            QtTest.QTest.mouseRelease(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 29))
            self.assertEqual({next(iter(write)) for write in writes}, {'duration1', 'duration2'})
            self.assertTrue(all(next(iter(write.values())) == 28 for write in writes))
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton,
                                    QtCore.Qt.KeyboardModifier.ControlModifier, point(1, 12))
            self.assertEqual(len(self.panel._selected_bars), 1)
            self.assertEqual(paths, ['/A'])
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 40))
            self.assertFalse(self.panel._selected_bars)
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 12))
            QtTest.QTest.keyClick(self.panel, QtCore.Qt.Key.Key_Escape)
            self.assertFalse(self.panel._selected_bars)

    def test_interrupted_splitter_restores_width(self):
        panel = self.panel
        left = QtCore.Qt.MouseButton.LeftButton
        for kind in (QtCore.QEvent.Type.FocusOut, QtCore.QEvent.Type.Hide,
                     QtCore.QEvent.Type.UngrabMouse, QtCore.QEvent.Type.WindowDeactivate,
                     QtCore.QEvent.Type.Leave):
            with self.subTest(event=kind):
                panel._label_width = 220
                QtTest.QTest.mousePress(panel, left, pos=QtCore.QPoint(220, 50))
                QtTest.QTest.mouseMove(panel, QtCore.QPoint(300, 50))
                self.assertEqual(panel._label_width, 300)
                if kind == QtCore.QEvent.Type.Leave:
                    QtTest.QTest.mouseRelease(panel, left, pos=QtCore.QPoint(300, 50))
                    panel._label_width = 220
                    QtTest.QTest.mousePress(panel, left, pos=QtCore.QPoint(220, 50))
                    QtTest.QTest.mouseMove(panel, QtCore.QPoint(300, 50))
                    with patch.object(QtWidgets.QApplication, 'mouseButtons', return_value=QtCore.Qt.MouseButton.NoButton):
                        self.app.sendEvent(panel, QtCore.QEvent(kind))
                else:
                    self.app.sendEvent(panel, QtCore.QEvent(kind))
                self.assertEqual(panel._label_width, 220)
                self.assertIsNone(panel._view)
                QtTest.QTest.mouseRelease(panel, left, pos=QtCore.QPoint(300, 50))

    def test_edges_take_priority_over_zero_ease_handles(self):
        _, rect, _, row = next(entry for entry in self.panel._layout()[0] if entry[0] == 'row')
        first, scale = self.panel._layout()[1:3]
        bar, easein, easeout = self.panel._bar(rect, first, scale, (row.start, row.duration, 0, 0))
        self.assertEqual(easein, bar.left() + 6)
        self.assertEqual(easeout, bar.right() - 6)
        y = bar.top() + 3
        self.assertEqual(self.panel._hit(QtCore.QPointF(bar.left() + 4, y)).part, 'left')
        self.assertEqual(self.panel._hit(QtCore.QPointF(bar.right() - 4, y)).part, 'right')
        self.assertEqual(self.panel._hit(QtCore.QPointF(easein, y)).part, 'easein')
        self.assertEqual(self.panel._hit(QtCore.QPointF(easeout, y)).part, 'easeout')

    def test_ruler_scrubs_and_frame_event_only_repaints(self):
        frames = []
        events = SimpleNamespace(FrameChanged=1, PlaybackFrameRangeChanged=2, GlobalFrameRangeChanged=3, ChannelListChanged=4)
        fake_hou = SimpleNamespace(frame=lambda: frames[-1] if frames else 1, setFrame=frames.append,
                                   playbarEvent=events, ui=SimpleNamespace(postRedrawFence=lambda: None))
        self.panel._active = True
        self.addCleanup(setattr, self.panel, '_active', False)
        with patch.dict(sys.modules, hou=fake_hou), patch.object(self.panel, 'update') as update, \
                patch.object(self.panel, 'repaint'), \
                patch.object(self.panel, 'refresh') as refresh, patch.object(model, 'collect') as collect:
            QtTest.QTest.mousePress(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(300, 10))
            QtTest.QTest.mouseMove(self.panel, QtCore.QPoint(400, 10))
            QtTest.QTest.mouseRelease(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(400, 10))
            first, scale = self.panel._layout()[1:3]
            self.assertEqual(frames, [round(first + 180 / scale)])
            update.reset_mock()
            self.panel._on_playbar_event(events.FrameChanged, 5)
            update.assert_called_once()
            refresh.assert_not_called()
            collect.assert_not_called()

    def test_active_layer_frame_refresh_waits_for_viewer_drag(self):
        panel = self.panel
        panel.hide()
        events = SimpleNamespace(FrameChanged=1, PlaybackFrameRangeChanged=2,
                                 GlobalFrameRangeChanged=3, ChannelListChanged=4)
        node = SimpleNamespace(sessionId=lambda: 11, type=lambda: SimpleNamespace(defaultState=lambda: ''))
        viewer = SimpleNamespace(currentNode=lambda: node, currentState=lambda: 'xform',
                                 enterCurrentNodeState=Mock(), qtScreenGeometry=lambda: QtCore.QRect(0, 0, 200, 200))
        fake_hou = SimpleNamespace(playbarEvent=events, undos=SimpleNamespace(disabler=nullcontext),
                                   getenv=lambda key: None, frame=lambda: 5)
        panel._active = True
        panel._display = replace(panel._display, current_layer=11)
        panel._layer_viewer = (viewer, None)
        self.addCleanup(setattr, panel, '_active', False)
        self.addCleanup(setattr, panel, '_layer_viewer', None)
        def mouse(kind):
            return QtGui.QMouseEvent(kind, QtCore.QPointF(50, 50), QtCore.QPointF(50, 50),
                                     QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.LeftButton,
                                     QtCore.Qt.KeyboardModifier.NoModifier)
        with patch.dict(sys.modules, hou=fake_hou):
            panel._on_playbar_event(events.FrameChanged, 5)
            self.assertEqual(viewer.enterCurrentNodeState.call_count, 1)
            panel.eventFilter(panel, mouse(QtCore.QEvent.Type.MouseButtonPress))
            with patch.object(QtWidgets.QApplication, 'mouseButtons', return_value=QtCore.Qt.MouseButton.LeftButton):
                panel._on_playbar_event(events.FrameChanged, 6)
            self.assertEqual(viewer.enterCurrentNodeState.call_count, 1)
            panel.eventFilter(panel, mouse(QtCore.QEvent.Type.MouseButtonRelease))
            self.app.processEvents()
            self.assertEqual(viewer.enterCurrentNodeState.call_count, 2)
            panel.eventFilter(panel, mouse(QtCore.QEvent.Type.MouseButtonPress))
            with patch.object(QtWidgets.QApplication, 'mouseButtons', return_value=QtCore.Qt.MouseButton.NoButton):
                panel._on_playbar_event(events.FrameChanged, 7)
            self.assertEqual(viewer.enterCurrentNodeState.call_count, 3)
            panel._display = replace(panel._display, current_layer=None)
            panel._on_playbar_event(events.FrameChanged, 8)
            self.assertEqual(viewer.enterCurrentNodeState.call_count, 3)

    def test_scrub_coalesces_moves_and_cancel_discards_pending_frame(self):
        frames = []
        fake_hou = SimpleNamespace(frame=lambda: frames[-1] if frames else 1, setFrame=frames.append,
                                   ui=SimpleNamespace(postRedrawFence=lambda: None))
        with patch.dict(sys.modules, hou=fake_hou), patch.object(self.panel, 'repaint') as repaint:
            self.panel._scrub(300)
            self.panel._scrub(350)
            self.panel._scrub(400)
            self.assertEqual(frames, [])
            self.app.processEvents()
            first, scale = self.panel._layout()[1:3]
            self.assertEqual(frames, [round(first + 180 / scale)])
            repaint.assert_called_once()
            self.panel._scrub(500)
            self.panel._cancel_gesture()
            self.app.processEvents()
            self.assertEqual(len(frames), 1)

    def test_playhead_and_range_marks_follow_view(self):
        import hou
        self.panel._view = (0, 50)
        with patch.object(hou, 'frame', return_value=20), \
                patch.object(hou.playbar, 'playbackRange', return_value=(10, 40)):
            image = self.panel.grab().toImage()
        _, first, scale, _ = self.panel._layout()
        x = round(self.panel.LABEL_WIDTH + (20 - first) * scale)
        mark = round(self.panel.LABEL_WIDTH + (10 - first) * scale)
        self.assertEqual(image.pixelColor(x, 90).getRgb()[:3], (240, 100, 80))
        self.assertEqual(image.pixelColor(mark, 25).getRgb()[:3], (240, 190, 80))

    def test_nested_layers_fold_without_hiding_batch_layer_or_other_rows(self):
        entries = self.panel._layout()[0]
        self.assertEqual([(kind, getattr(value, 'node_id', None))
                          for kind, _, _, value in entries],
                         [('header', None), ('row', None), ('layer', 11),
                          ('row', None), ('layer', 12), ('layer', 13), ('warning', None)])
        self.assertEqual([rect.left() for kind, rect, _, _ in entries if kind == 'layer'], [24, 24, 0])
        rect = next(rect for kind, rect, _, _ in entries if kind == 'row')
        fake_hou = SimpleNamespace(node=lambda path: object())
        with patch.dict(sys.modules, hou=fake_hou):
            point = QtCore.QPoint(15, int(rect.center().y()))
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual([value.node_id for kind, _, _, value in self.panel._layout()[0]
                              if kind == 'layer'], [12, 13])
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual([value.node_id for kind, _, _, value in self.panel._layout()[0]
                          if kind == 'layer'], [11, 12, 13])

    def test_target_changes_and_duplicate_rows_have_one_layer_owner(self):
        duplicate = replace(self.rows[1], target='/A', paths=('/A',))
        section = replace(self.section, rows=(self.rows[0], duplicate))
        grouped = model.row_layers(section)
        self.assertEqual([layer.node_id for layer in grouped[2]], [11])
        self.assertEqual([layer.node_id for layer in grouped[None]], [12, 13])
        pattern = replace(self.rows[0], target='/**', paths=('/A',))
        grouped = model.row_layers(replace(self.section, rows=(pattern,)))
        self.assertEqual([layer.node_id for layer in grouped[None]], [11, 12, 13])

    def test_row_tree_retains_original_rows_and_only_derives_scheduled_ancestors(self):
        targets = ('/Product/Body/A', '/Other/B', '/Product/Body/C', '/Product/Body/A',
                   '/Product/Body', '/Root', '/Product/**', '/Product/Body/A /Other/B',
                   '%collection', '', '/Missing/Child')
        rows = tuple(replace(self.rows[0], index=i, target=target,
                             paths=((target,) if i <= 6 else ('/Product/Body/A', '/Other/B') if i < 10 else ()))
                     for i, target in enumerate(targets, 1))
        section = replace(self.section, rows=rows)
        tree = model.row_tree(section)
        self.assertEqual([value.path if isinstance(value, model.RowGroup) else value.index
                          for value in tree], ['/Product', '/Other', 6, 7, 8, 9, 10, 11])
        product = tree[0]
        self.assertEqual(product.path, '/Product')
        self.assertEqual(product.children[0].path, '/Product/Body')
        self.assertEqual([row.index for row in product.children[0].children], [1, 3, 4])
        self.assertIs(product.children[1], rows[4])
        self.assertIs(product.children[0].children[2], rows[3])
        self.assertEqual(section.rows, rows)
        changed = replace(section, rows=(replace(rows[0], target='/New/Leaf', paths=('/New/Leaf',)),))
        self.assertEqual(model.row_tree(changed)[0].path, '/New')
        self.assertEqual(model.row_tree(replace(changed, rows=())), ())

    def test_group_fold_preserves_viewer_selection_and_bottom_layers_without_refresh(self):
        rows = tuple(replace(row, target='/Product' + row.target, paths=('/Product' + row.target,))
                     for row in self.rows)
        nested = tuple(replace(layer, paths=tuple('/Product' + path for path in layer.paths))
                       for layer in self.layers)
        section = replace(self.section, rows=rows, layers=nested)
        self.panel._display = DisplaySnapshot((section,), selected=('/Product/B',), first=1, last=50,
                                              current_layer=12)
        viewer_state = (object(), object())
        self.panel._layer_viewer = viewer_state
        self.addCleanup(setattr, self.panel, '_layer_viewer', None)
        _, rect, _, group = next(entry for entry in self.panel._layout()[0] if entry[0] == 'group')
        height = self.panel._layout()[3]
        point = QtCore.QPoint(15, int(rect.center().y()))
        with patch.object(self.panel, 'refresh') as refresh, \
                patch.object(self.panel, '_restore_layer_viewer') as restore, \
                patch.object(model, 'select_row') as select:
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual([kind for kind, _, _, _ in self.panel._layout()[0]],
                             ['header', 'group', 'layer', 'warning'])
            self.assertEqual(self.panel._display.selected, ('/Product/B',))
            self.assertEqual(self.panel._display.current_layer, 12)
            self.assertIs(self.panel._layer_viewer, viewer_state)
            self.assertLess(self.panel.minimumHeight(), height)
            self.assertEqual(self.panel._layout()[2], (self.panel.width() - self.panel.LABEL_WIDTH) / 49)
            refresh.assert_not_called()
            restore.assert_not_called()
            select.assert_not_called()
            for selected, current in ((('/Product/B',), None), ((), 12)):
                self.panel._display = replace(self.panel._display, selected=selected, current_layer=current)
                image = self.panel.grab().toImage()
                color = self.panel.palette().highlight().color()
                self.assertEqual(image.pixelColor(self.panel.width() - 5, int(rect.center().y())),
                                 QtGui.QColor(round(color.red() * .1), round(color.green() * .1),
                                              round(color.blue() * .1)))
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Mouse, point,
                                           self.panel.mapToGlobal(point))
            restore.side_effect = AssertionError('Group context menu exited layer Viewer')
            with patch.dict(sys.modules, hou=SimpleNamespace(node=lambda path: object())):
                self.panel.contextMenuEvent(event)
            refresh.assert_not_called()
            restore.assert_not_called()
        self.assertEqual([value.index for kind, _, _, value in self.panel._layout()[0] if kind == 'row'], [1, 2])
        self.assertEqual(group.path, '/Product')

    def test_tree_labels_and_path_tooltips(self):
        target = '/Product/Body/Left'
        rows = (replace(self.rows[0], target=target, paths=(target,), warning='Input sample warning'),
                replace(self.rows[1], target='/Missing/Thing', paths=()))
        nested = replace(self.layers[0], paths=(target,))
        batch = replace(self.layers[2], paths=(target, '/Product/Leg/Foot'), warnings=())
        curve = replace(self.layers[1], name='Clock', paths=(target,), kind='curve')
        section = replace(self.section, rows=rows, layers=(nested, curve, batch))
        self.panel._display = DisplaySnapshot((section,), first=1, last=50)
        self.panel.resize(1200, 500)
        self.panel._label_width = 500
        texts = []
        painter_type = QtGui.QPainter

        class RecordingPainter:
            RenderHint = painter_type.RenderHint

            def __init__(self, *args):
                self.painter = painter_type(*args)

            def __del__(self):
                self.painter.end()

            def __getattr__(self, name):
                return getattr(self.painter, name)

            def drawText(self, *args):
                if isinstance(args[-1], str):
                    texts.append(args[-1])
                return self.painter.drawText(*args)

        with patch('motion_mixer_v2.timeline_panel.QtGui.QPainter', RecordingPainter):
            self.panel.grab()
        self.assertTrue(any(text.endswith('  Product/Body') for text in texts), texts)
        self.assertIn('1  Left', texts)
        self.assertIn('⚠', texts)
        self.assertIn('2  /Missing/Thing', texts)
        self.assertTrue(any(text.endswith(' / A') for text in texts), texts)
        self.assertTrue(any(text.endswith(' / Clock') for text in texts), texts)
        self.assertTrue(any(text.endswith(' / Batch   Left Foot') for text in texts), texts)
        entries = self.panel._layout()[0]
        for kind, rect, _, value in entries:
            if kind not in ('group', 'row', 'layer'):
                continue
            expected = (value.path if kind == 'group' else '\n'.join(filter(None, (value.target, value.warning)))
                        if kind == 'row' else '\n'.join(value.paths))
            point = QtCore.QPoint(5, int(rect.center().y()))
            event = QtGui.QHelpEvent(QtCore.QEvent.Type.ToolTip, point, self.panel.mapToGlobal(point))
            with patch.object(QtWidgets.QToolTip, 'showText') as show:
                self.app.sendEvent(self.panel, event)
                self.assertEqual(show.call_args.args[1], expected)
        point = QtCore.QPoint(self.panel._label_width + 5, int(entries[1][1].center().y()))
        event = QtGui.QHelpEvent(QtCore.QEvent.Type.ToolTip, point, self.panel.mapToGlobal(point))
        with patch.object(QtWidgets.QToolTip, 'showText') as show:
            self.app.sendEvent(self.panel, event)
            show.assert_not_called()

    def test_deep_group_indent_keeps_row_arrows_and_timeline_hits_separate(self):
        target = '/' + '/'.join('Part' + str(i) for i in range(20))
        row = replace(self.rows[0], target=target, paths=(target,))
        layer = replace(self.layers[0], paths=(target,))
        section = replace(self.section, rows=(row,), layers=(layer,))
        self.panel._display = DisplaySnapshot((section,), first=1, last=50)
        entries, first, scale, _ = self.panel._layout()
        rect = next(rect for kind, rect, _, _ in entries if kind == 'row')
        self.assertLessEqual(rect.left(), self.panel.LABEL_WIDTH - 100)
        fold_point = QtCore.QPointF(rect.left() + 15, rect.center().y())
        self.assertEqual(self.panel._hit(fold_point).kind, 'row_fold')
        bar, _, _ = self.panel._bar(rect, first, scale, (row.start, row.duration, 0, 0))
        self.assertEqual(bar.left(), self.panel.LABEL_WIDTH)
        self.assertEqual(self.panel._hit(QtCore.QPointF(bar.center().x(), bar.bottom() - 4)).part, 'body')
        fake_hou = SimpleNamespace(node=lambda path: object())
        with patch.dict(sys.modules, hou=fake_hou):
            QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton,
                                   pos=fold_point.toPoint())
        self.assertFalse(any(kind == 'layer' for kind, _, _, _ in self.panel._layout()[0]))
        self.assertEqual(len([entry for entry in self.panel._layout()[0] if entry[0] == 'row']), 1)

    def test_layer_switch_reads_viewer_selection_then_row_click_restores_outer_selection(self):
        class Network:
            def selection(self):
                return ('/A',)

        outer = Network()
        inner = SimpleNamespace(parent=lambda: outer)
        current = self.layers[1]
        viewer = SimpleNamespace(pwd=lambda: inner,
                                 currentSceneGraphSelection=lambda: ('/B',),
                                 currentNode=lambda: SimpleNamespace(sessionId=lambda: current.node_id,
                                                                   userData=lambda key: '1'),
                                 setPwd=lambda node: None)
        root = SimpleNamespace(parent=lambda: outer, path=lambda: '/host', stage=lambda: None,
                               input=lambda index: None, sessionId=lambda: 1, errors=lambda: ())
        fake_hou = SimpleNamespace(LopNetwork=Network, playbar=SimpleNamespace(frameRange=lambda: (1, 50)),
                                   node=lambda path: root, nodeBySessionId=lambda ident: SimpleNamespace(
                                       evalParm=lambda name: 1, evalParmTuple=lambda name: (1, 50)),
                                   undos=SimpleNamespace(disabler=nullcontext))
        self.panel._active = True
        self.addCleanup(setattr, self.panel, '_active', False)
        self.panel._root = root
        self.panel._layer_viewer = (viewer, outer)
        with patch.dict(sys.modules, hou=fake_hou), \
                patch.object(self.panel, '_bind_nodes'), \
                patch.object(model, 'collect', return_value=(self.section,)), \
                patch('motion_mixer_v2.layers.keyframes', return_value=()):
            self.panel.refresh()
            self.assertEqual(self.panel._display.selected, ('/B',))
            self.assertIs(self.panel._selection_owner(), outer)
            self.assertEqual(model.highlighted_rows(self.section, self.panel._display.selected), (2,))
            self.assertEqual(self.panel._display.current_layer, 12)
            current = self.layers[0]
            viewer.currentSceneGraphSelection = lambda: ('/A',)
            self.panel.refresh()
            self.assertEqual(self.panel._display.current_layer, 11)
            rect = next(rect for kind, rect, _, _ in self.panel._layout()[0] if kind == 'row')
            with patch.object(model, 'select_row'):
                QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton,
                                       pos=QtCore.QPoint(80, int(rect.center().y())))
            self.assertIsNone(self.panel._layer_viewer)
            self.assertIs(self.panel._selection_owner(), outer)
            self.assertEqual(self.panel._display.selected, ('/A',))
            self.assertIsNone(self.panel._display.current_layer)

    def test_viewer_selection_switches_only_to_unique_matching_layer(self):
        class Network:
            def selection(self):
                return ()

        outer = Network()
        current = SimpleNamespace(sessionId=lambda: 11, userData=lambda key: '1')
        other = SimpleNamespace(sessionId=lambda: 12, userData=lambda key: '1')
        viewer = SimpleNamespace(pwd=lambda: SimpleNamespace(parent=lambda: outer),
                                 current=lambda: None, selection=('/A',))
        viewer.current = current
        viewer.currentNode = lambda: viewer.current
        viewer.currentSceneGraphSelection = lambda: viewer.selection
        viewer.setCurrentSceneGraphSelection = lambda paths: setattr(viewer, 'selection', tuple(paths))
        viewer.setPwd = lambda pwd: None
        root = SimpleNamespace(parent=lambda: outer, path=lambda: '/host', stage=lambda: None,
                               input=lambda index: None, sessionId=lambda: 1, errors=lambda: ())
        fake_hou = SimpleNamespace(LopNetwork=Network, playbar=SimpleNamespace(frameRange=lambda: (1, 50)),
                                   nodeBySessionId=lambda ident: (SimpleNamespace(evalParm=lambda name: 1, evalParmTuple=lambda name: (1, 50))
                                                                   if ident == 1 else other), node=lambda path: root,
                                   undos=SimpleNamespace(disabler=nullcontext))
        self.panel._active = True
        self.addCleanup(setattr, self.panel, '_active', False)
        self.panel._root = root
        self.panel._layer_viewer = (viewer, outer)
        self.addCleanup(setattr, self.panel, '_layer_viewer', None)
        section = replace(self.section, layers=self.layers[:2])

        def select(node, viewer):
            viewer.current = node
            viewer.selection = ('/B',)

        with patch.dict(sys.modules, hou=fake_hou), patch.object(self.panel, '_bind_nodes'), \
                patch.object(model, 'collect', side_effect=lambda *args, **kwargs: (section,)), \
                patch('motion_mixer_v2.layers.select', side_effect=select), \
                patch('motion_mixer_v2.layers.keyframes', return_value=()):
            self.panel.refresh()
            self.assertEqual(self.panel._display.current_layer, 11)
            viewer.selection = ('/B/child',)
            self.panel._sync_layer_viewer()
            self.panel.refresh()
            self.assertEqual(self.panel._display.current_layer, 12)
            self.assertEqual(viewer.selection, ('/B/child',))
            viewer.selection = ('/Unmatched',)
            self.panel.refresh()
            self.assertIsNone(self.panel._display.current_layer)
            self.assertIs(viewer.current, other)
            self.assertEqual(viewer.selection, ('/Unmatched',))
            viewer.selection = ()
            self.panel.refresh()
            self.assertIsNone(self.panel._display.current_layer)
            viewer.current = current
            viewer.selection = ('/A', '/B')
            self.panel.refresh()
            self.assertEqual(self.panel._display.current_layer, 11)
            section = replace(section, layers=self.layers)
            viewer.selection = ('/B',)
            self.panel.refresh()
            self.assertIsNone(self.panel._display.current_layer)
            self.assertIs(viewer.current, current)
            self.assertEqual(viewer.selection, ('/B',))

    def test_full_refresh_takes_priority_over_queued_key_refresh(self):
        self.panel._active = True
        self.addCleanup(setattr, self.panel, '_active', False)
        for order in ((True, False), (False, True)):
            with patch.object(QtCore.QTimer, 'singleShot') as schedule, \
                    patch.object(self.panel, 'refresh') as refresh:
                for keys_only in order:
                    self.panel._queue_refresh(keys_only=keys_only)
                schedule.assert_called_once()
                schedule.call_args.args[1]()
                refresh.assert_called_once()
                self.panel._queued = False
                self.panel._keys_only = False

    def test_selection_event_subscription_follows_the_viewer_network(self):
        class Network:
            def addEventCallback(self, events, callback):
                pass

            def removeEventCallback(self, events, callback):
                pass

        outer, inner = Network(), Network()
        viewer_pwd = SimpleNamespace(parent=lambda: inner,
                                     addEventCallback=lambda *args: None,
                                     removeEventCallback=lambda *args: None)
        root = SimpleNamespace(parent=lambda: outer, path=lambda: '/host', stage=lambda: None, input=lambda index: None)
        self.panel._root = root
        self.panel._layer_viewer = (SimpleNamespace(pwd=lambda: viewer_pwd), outer)
        events = ('ParmTupleChanged', 'ParmTupleAnimated', 'ParmTupleChannelChanged', 'InputRewired', 'InputDataChanged',
                  'NameChanged', 'FlagChanged', 'AppearanceChanged', 'BeingDeleted',
                  'ChildCreated', 'ChildDeleted', 'ChildSwitched', 'ChildSelectionChanged', 'SelectionChanged')
        fake_hou = SimpleNamespace(LopNetwork=Network,
                                   nodeEventType=SimpleNamespace(**{name: name for name in events}))
        with patch.dict(sys.modules, hou=fake_hou), \
                patch.object(self.panel, '_target_node', return_value=None), \
                patch.object(self.panel, '_context_network', return_value=outer):
            self.panel._bind_nodes()
            self.assertIn((inner, ('SelectionChanged',)), self.panel._registrations)
            self.assertNotIn((viewer_pwd, ('SelectionChanged',)), self.panel._registrations)
            self.assertNotIn((outer, ('SelectionChanged',)), self.panel._registrations)
            self.panel._layer_viewer = None
            self.panel._bind_nodes()
            self.assertIn((outer, ('SelectionChanged',)), self.panel._registrations)
            self.assertNotIn((inner, ('SelectionChanged',)), self.panel._registrations)
            self.panel._detach_nodes()

    def test_default_duration_uses_own_samples_then_authored_range_then_playbar(self):
        stage = SimpleNamespace(GetPrimAtPath=lambda path: path, GetTimeCodesPerSecond=lambda: 48,
                                HasAuthoredTimeCodeRange=lambda: True,
                                GetStartTimeCode=lambda: 20, GetEndTimeCode=lambda: 80)
        node = SimpleNamespace(input=lambda index: SimpleNamespace(stage=lambda: stage),
                               evalParm=lambda name: '/A')
        samples = {'/A': (10, 58), '/A/Child': (-100, 500), '/B': (22, 106)}
        fake_hou = SimpleNamespace(fps=lambda: 24, playbar=SimpleNamespace(playbackRange=lambda: (7, 107)),
                                   LopSelectionRule=lambda target: SimpleNamespace(
                                       expandedPaths=lambda **kwargs: tuple(target.split())))
        def read_motion(stage, paths, **kwargs):
            return SimpleNamespace(prims={path: SimpleNamespace(attributes={
                'op': SimpleNamespace(times=samples[path])}) for path in paths})
        with patch.dict(sys.modules, hou=fake_hou), patch.object(model, 'read_motion', read_motion):
            self.assertEqual(model.default_duration(node, 1), 24)
            node.evalParm = lambda name: '/A /B'
            self.assertEqual(model.default_duration(node, 1), 48)
            samples['/A'] = (25,)
            node.evalParm = lambda name: '/A'
            self.assertEqual(model.default_duration(node, 1), 30)
            samples['/A'] = ()
            self.assertEqual(model.default_duration(node, 1), 30)
            stage.HasAuthoredTimeCodeRange = lambda: False
            self.assertEqual(model.default_duration(node, 1), 100)
            stage.HasAuthoredTimeCodeRange = lambda: True
            stage.GetEndTimeCode = lambda: 20
            self.assertEqual(model.default_duration(node, 1), 100)
            fake_hou.playbar.playbackRange = lambda: (7, 7)
            self.assertEqual(model.default_duration(node, 1), 1)

    def test_ui_comfort_visuals_hud_and_layer_editing_banner(self):
        from motion_mixer_v2 import timeline_gestures as g
        from motion_mixer_v2.strings import tr
        fake_hou = SimpleNamespace(frame=lambda: 1, getenv=lambda key: None,
                                   playbar=SimpleNamespace(playbackRange=lambda: (1, 50)))
        rows = (replace(self.rows[0], start=10, duration=20, ease_in=6, ease_out=4),
                replace(self.rows[1], start=10, duration=20, ease_in=0, ease_out=0))
        active_layer = replace(self.layers[0], bypassed=False, kind='offset')
        bypassed_layer = replace(self.layers[1], bypassed=True, kind='curve')
        section = replace(self.section, rows=rows, layers=(active_layer, bypassed_layer))
        self.panel._display = DisplaySnapshot((section,), selected=('/A',), first=1, last=50,
                                              current_layer=active_layer.node_id)
        self.panel._layer_keys = {active_layer.node_id: (15,), bypassed_layer.node_id: (15,)}
        self.panel._layer_ranges = {active_layer.node_id: (((10, 30),), (1, 50)),
                                    bypassed_layer.node_id: (((10, 30),), (1, 50))}
        self.panel._layer_viewer = (object(), object())
        self.addCleanup(setattr, self.panel, '_layer_viewer', None)
        self.panel.resize(1000, 400)
        with patch.dict(sys.modules, hou=fake_hou):
            image = self.panel.grab().toImage()
        entries, first, scale, _ = self.panel._layout()
        header_rect = next(rect for kind, rect, _, _ in entries if kind == 'header')
        self.assertEqual(header_rect.top(), 0)
        self.assertEqual(header_rect.width(), self.panel._label_width)
        row_rects = [rect for kind, rect, _, _ in entries if kind == 'row']
        # A6: highlighted row name cell has tint distinct from unhighlighted row.
        self.assertNotEqual(image.pixelColor(60, int(row_rects[0].center().y())),
                            image.pixelColor(60, int(row_rects[1].center().y())))
        # A4: eased bar start pixel is brighter than uneased bar start pixel.
        x_ease = round(self.panel._label_width + (10.5 - first) * scale)
        self.assertGreater(image.pixelColor(x_ease, int(row_rects[0].top() + 18)).lightness(),
                           image.pixelColor(x_ease, int(row_rects[1].top() + 18)).lightness())
        # A5: bypassed layer keyframe diamond is muted compared to active layer keyframe diamond.
        layer_rects = [rect for kind, rect, _, _ in entries if kind == 'layer']
        x_key = round(self.panel._label_width + (15 - first) * scale)
        self.assertGreater(image.pixelColor(x_key, int(layer_rects[0].center().y())).saturation(),
                           image.pixelColor(x_key, int(layer_rects[1].center().y())).saturation())
        # A3 & A10: drag HUD and layer editing banner text render.
        key = (self.panel._row_key(section, rows[0]), 0)
        self.panel._gesture = g.Bars('left', (300, 120), g.Hit('bar', section=section, row=rows[0],
                                     bar=g.Bar(key, 10, 20, 6, 4)), self.panel._gesture_context(),
                                     'body', frozenset((key,)), values=((key, (14, 20, 6, 4)),))
        texts = []
        painter_type = QtGui.QPainter

        class RecordingPainter:
            RenderHint = painter_type.RenderHint

            def __init__(self, *args):
                self.painter = painter_type(*args)

            def __del__(self):
                self.painter.end()

            def __getattr__(self, name):
                return getattr(self.painter, name)

            def drawText(self, *args):
                if isinstance(args[-1], str):
                    texts.append(args[-1])
                return self.painter.drawText(*args)

        with patch.dict(sys.modules, hou=fake_hou), \
                patch('motion_mixer_v2.timeline_panel.QtGui.QPainter', RecordingPainter):
            self.panel.grab()
        self.assertTrue(any(tr('layer_editing', name=active_layer.name) in text for text in texts), texts)
        self.assertIn(tr('drag_bar_hud', start='14', dur='20', ei='6', eo='4'), texts)


if __name__ == '__main__':
    unittest.main()
