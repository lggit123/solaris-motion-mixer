import unittest

import hou
from motion_mixer_v2 import timeline_model as model
from motion_mixer_v2.retime import mapped_progress, retime_layer
from motion_mixer_v2.lop import rows_from_node


class SegmentsTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'segments_test')
        self.source = self.network.createNode('pythonscript')
        self.source.parm('python').set('''from pxr import UsdGeom
s = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(s, '/A').AddTranslateOp()
op.Set((0, 0, 0), 1)
op.Set((24, 0, 0), 25)
''')
        self.node = self.network.createNode('mmv2_motion_retime')
        self.node.setInput(0, self.source)
        self.node.parm('outputrangemode').set(1)
        self.node.parmTuple('outputrange').deleteAllKeyframes()
        self.node.parmTuple('outputrange').set((1, 40))
        self.node.parm('rows').set(1)
        self.node.setParms({'target1': '/A', 'start1': 1, 'duration1': 24,
                            'easein1': 4, 'easeout1': 6})

    def tearDown(self):
        with hou.undos.disabler():
            self.network.destroy()

    def row(self):
        return rows_from_node(self.node, self.source.stage())[0]

    def test_cut_move_stretch_merge_and_undo(self):
        original = self.row()
        before = [mapped_progress(f / 4, original) for f in range(0, 140)]
        hou.undos.clear()
        model.cut_segment(self.node, 1, 0, 13)
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        cut = self.row()
        for f, expected in enumerate(before):
            self.assertAlmostEqual(mapped_progress(f / 4, cut), expected, places=12)
        hou.undos.performUndo()
        self.assertEqual(self.node.evalParm('segments1'), 0)
        hou.undos.performRedo()
        model.move_segment(self.node, 1, 1, 18)
        moved = self.row()
        self.assertAlmostEqual(mapped_progress(15, moved), mapped_progress(13, moved))
        model.stretch_segment(self.node, 1, 1, 18, 24)
        self.assertEqual(self.row().segments[1].ease_out, 12)
        model.merge_segment(self.node, 1, 0)
        self.assertEqual(self.node.evalParm('segments1'), 0)
        self.assertEqual(self.node.evalParm('duration1'), 41)

    def test_batch_panel_cut_merge_and_undo(self):
        from unittest.mock import patch
        from PySide6 import QtCore, QtGui, QtTest, QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        from motion_mixer_v2.strings import tr
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.node.parm('rows').set(2)
        self.node.setParms({'target2': '/A', 'start2': 1, 'duration2': 24})
        panel = TimelinePanel(root=self.node)
        self.addCleanup(panel.dispose)
        panel.resize(900, 500)
        panel.show()
        app.processEvents()
        panel._view = (0, 50)
        def point(row, frame):
            rect = [entry[1] for entry in panel._layout()[0] if entry[0] == 'row'][row]
            _, first, scale, _ = panel._layout()
            return QtCore.QPoint(round(panel.LABEL_WIDTH + (frame - first) * scale), round(rect.top() + 23))
        hou.undos.clear()
        QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 8))
        QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton,
                                QtCore.Qt.KeyboardModifier.ControlModifier, point(1, 8))
        self.assertEqual(len(panel._selected_bars), 2)
        self.assertFalse(hou.undos.undoLabels())
        hou.undos.clear()
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 8))
        QtTest.QTest.mouseMove(panel, point(0, 12))
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 12))
        self.assertEqual([self.node.evalParm(f'start{i}') for i in (1, 2)], [5, 5])
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        hou.undos.performUndo()
        self.assertEqual([self.node.evalParm(f'start{i}') for i in (1, 2)], [1, 1])
        panel.refresh()
        hou.setFrame(13)
        hou.undos.clear()
        def choose(text):
            def pick():
                menu = QtWidgets.QApplication.activePopupWidget()
                action = next(a for a in menu.actions() if a.text() == tr(text))
                self.assertTrue(action.isEnabled())
                QtTest.QTest.mouseClick(menu, QtCore.Qt.MouseButton.LeftButton,
                                        pos=menu.actionGeometry(action).center())
            QtCore.QTimer.singleShot(0, pick)
            with patch.object(QtWidgets.QMessageBox, 'warning', side_effect=AssertionError):
                pos = point(0, 8)
                panel.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard,
                                                               pos, panel.mapToGlobal(pos)))
        choose('cut_segment')
        self.assertEqual([self.node.evalParm(f'segments{i}') for i in (1, 2)], [2, 2])
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        hou.undos.performUndo()
        self.assertEqual([self.node.evalParm(f'segments{i}') for i in (1, 2)], [0, 0])
        hou.undos.performRedo()
        panel.refresh()
        QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point(0, 8))
        QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton,
                                QtCore.Qt.KeyboardModifier.ControlModifier, point(1, 8))
        hou.undos.clear()
        choose('merge_segment')
        self.assertEqual([self.node.evalParm(f'segments{i}') for i in (1, 2)], [0, 0])
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        hou.undos.performUndo()
        self.assertEqual([self.node.evalParm(f'segments{i}') for i in (1, 2)], [2, 2])

    def test_stagger_pick_order_and_segments(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.node.parm('rows').set(3)
        self.node.setParms({'target2': '/B', 'start2': 1, 'duration2': 24,
                            'target3': '/C', 'start3': 1, 'duration3': 24})
        panel = TimelinePanel(root=self.node)
        self.addCleanup(panel.dispose)
        panel.resize(900, 500)
        panel.show()
        app.processEvents()
        panel._view = (0, 60)

        def click(row, frame=8, ctrl=False):
            rect = [entry[1] for entry in panel._layout()[0] if entry[0] == 'row'][row]
            _, first, scale, _ = panel._layout()
            point = QtCore.QPoint(round(panel.LABEL_WIDTH + (frame - first) * scale), round(rect.top() + 23))
            modifier = (QtCore.Qt.KeyboardModifier.ControlModifier if ctrl
                        else QtCore.Qt.KeyboardModifier.NoModifier)
            QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, modifier, point)

        click(2)
        click(0, ctrl=True)
        click(1, ctrl=True)
        self.assertEqual(panel.selection_order(), ('C', 'A', 'B'))
        click(0, ctrl=True)
        self.assertEqual(panel.selection_order(), ('C', 'B'))
        click(0, ctrl=True)
        self.assertEqual(panel.selection_order(), ('C', 'B', 'A'))
        hou.undos.clear()
        self.assertEqual(panel.stagger_selection(-3), 2)
        self.assertEqual([self.node.evalParm(f'start{i}') for i in (1, 2, 3)], [-5, -2, 1])
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        hou.undos.performUndo()
        panel.refresh()
        click(0)
        self.assertEqual(panel.stagger_selection(5), 0)
        self.assertEqual(self.node.evalParm('start1'), 1)
        model.cut_segment(self.node, 1, 0, 13)
        panel.refresh()
        click(0, 6)
        click(0, 18, ctrl=True)
        self.assertEqual(panel.selection_order(), ('A [1]', 'A [2]'))
        panel.stagger_selection(4)
        self.assertEqual(self.node.evalParm('segstart1_1'), 1)
        self.assertEqual(self.node.evalParm('segstart1_2'), 17)

    def test_ramp_cut_clamps_and_reverse(self):
        before = self.row()
        model.cut_segment(self.node, 1, 0, 2)
        after = self.row()
        self.assertEqual(after.segments[0].ease_in, 1)
        self.assertAlmostEqual(mapped_progress(2, before), mapped_progress(2, after))
        self.node.parm('reverse1').set(1)
        self.assertAlmostEqual(mapped_progress(2, self.row()), 1 - mapped_progress(2, after))
        model.merge_segment(self.node, 1, 0)
        self.assertEqual(self.node.evalParm('segments1'), 0)

    def test_cooked_output_gap_and_passthrough(self):
        model.cut_segment(self.node, 1, 0, 13)
        model.move_segment(self.node, 1, 1, 18)
        stage = self.node.stage()
        attr = stage.GetPrimAtPath('/A').GetAttribute('xformOp:translate')
        self.assertAlmostEqual(attr.Get(13)[0], attr.Get(16)[0])
        self.assertGreater(attr.Get(22)[0], attr.Get(18)[0])
        self.node.setParms({'prehold1': 0, 'posthold1': 0})
        row = self.row()
        self.assertIsNone(mapped_progress(0, row))
        self.assertIsNone(mapped_progress(40, row))

    def test_time_curve_precedes_segment_clock(self):
        model.cut_segment(self.node, 1, 0, 13)
        model.move_segment(self.node, 1, 1, 18)
        row = self.row()
        mapped = (13, 16, 18, 22)
        stage = self.source.stage()
        layer = retime_layer(stage, [row], 1, 4, hou.fps(), {'/A': mapped}, trim=False)
        for frame, clock in enumerate(mapped, 1):
            value = layer.QueryTimeSample('/A.xformOp:translate', frame)[0]
            self.assertAlmostEqual(value, 24 * mapped_progress(clock, row), places=5)

    def test_neighbour_clamps(self):
        model.cut_segment(self.node, 1, 0, 13)
        model.move_segment(self.node, 1, 1, 0)
        self.assertEqual(self.row().segments[1].start, 13)
        model.stretch_segment(self.node, 1, 0, 1, 30)
        self.assertEqual(self.row().segments[0].duration, 12)

    def test_cut_outgoing_ramp_and_stagger(self):
        before = self.row()
        model.cut_segment(self.node, 1, 0, 24)
        after = self.row()
        self.assertEqual(after.segments[1].ease_out, 1)
        self.assertAlmostEqual(mapped_progress(24, before), mapped_progress(24, after))
        self.node.parm('stagger1').set(3)
        self.assertAlmostEqual(mapped_progress(27, self.row(), 1), mapped_progress(24, after))

    def test_row_expression_survives_cut_and_merge(self):
        self.node.parm('duration1').setExpression('20+4')
        model.cut_segment(self.node, 1, 0, 13)
        model.merge_segment(self.node, 1, 0)
        self.assertEqual(self.node.parm('duration1').expression(), '20+4')

    def test_unaffected_segment_expression_survives(self):
        model.cut_segment(self.node, 1, 0, 9)
        model.cut_segment(self.node, 1, 1, 17)
        self.node.parm('segeaseout1_3').setExpression('3+3')
        model.move_segment(self.node, 1, 0, 0)
        model.cut_segment(self.node, 1, 0, 4)
        self.assertEqual(self.node.parm('segeaseout1_4').expression(), '3+3')
        model.merge_segment(self.node, 1, 0)
        self.assertEqual(self.node.parm('segeaseout1_3').expression(), '3+3')

    def test_merge_restores_untouched_row(self):
        names = ('start1', 'duration1', 'easein1', 'easeout1')
        before = tuple(self.node.evalParm(n) for n in names)
        before_code = self.node.asCode()
        model.cut_segment(self.node, 1, 0, 13)
        model.merge_segment(self.node, 1, 0)
        self.assertEqual(tuple(self.node.evalParm(n) for n in names), before)
        self.assertEqual(self.node.evalParm('segments1'), 0)
        self.assertEqual(self.node.asCode(), before_code)
