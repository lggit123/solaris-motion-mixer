import unittest

import hou
from PySide6 import QtCore, QtTest, QtWidgets

from motion_mixer_v2 import layers
from motion_mixer_v2.timeline_panel import TimelinePanel


class LayerKeySelectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'key_selection_test')
        source = self.network.createNode('pythonscript')
        source.parm('python').set("from pxr import UsdGeom\nstage = hou.pwd().editableStage()\nfor path in ('/A', '/B'):\n    UsdGeom.Xform.Define(stage, path)")
        self.host = self.network.createNode('mmv2_motion_retime')
        self.host.setInput(0, source)
        self.host.parm('outputrangemode').set(1)
        self.host.parmTuple('outputrange').deleteAllKeyframes()
        self.host.parmTuple('outputrange').set((1, 30))
        self.host.parm('rows').set(1)
        self.host.parm('target1').set('/A')
        self.host.parm('duration1').set(20)
        self.layer = layers.add(self.host, selection_provider=lambda node: ('/A',))
        self.other = layers.add(self.host, selection_provider=lambda node: ('/B',))
        for node, frames in ((self.layer, (3, 15)), (self.other, (7, 18))):
            for frame in frames:
                key = hou.Keyframe()
                key.setFrame(frame)
                key.setValue(frame)
                node.parm('tx').setKeyframe(key)
        self.panel = TimelinePanel(root=self.host)
        self.panel.resize(900, 400)
        self.panel._view = (0, 30)
        self.panel.show()
        self.app.processEvents()

    def tearDown(self):
        self.panel.dispose()
        self.panel.close()
        self.network.destroy()

    def point(self, node, frame, dy=0):
        entries, first, scale, _ = self.panel._layout()
        row = next(rect for kind, rect, _, layer in entries
                   if kind == 'layer' and layer.node_id == node.sessionId())
        return QtCore.QPoint(round(self.panel._label_width + (frame - first) * scale),
                             round(row.center().y() + dy))

    def test_pick_toggle_band_escape_and_bar_exclusivity(self):
        left = QtCore.Qt.MouseButton.LeftButton
        ctrl = QtCore.Qt.KeyboardModifier.ControlModifier
        panel = self.panel
        a = (self.layer.sessionId(), 3.0)
        b = (self.layer.sessionId(), 15.0)
        c = (self.other.sessionId(), 7.0)
        QtTest.QTest.mouseClick(panel, left, pos=self.point(self.layer, 3))
        self.assertEqual(panel._selected_keys, {a})
        QtTest.QTest.mouseClick(panel, left, ctrl, self.point(self.layer, 15))
        self.assertEqual(panel._selected_keys, {a, b})
        QtTest.QTest.mouseClick(panel, left, ctrl, self.point(self.layer, 3))
        self.assertEqual(panel._selected_keys, {b})
        start = self.point(self.layer, 2, -10)
        end = self.point(self.other, 10, 10)
        QtTest.QTest.mousePress(panel, left, pos=start)
        QtTest.QTest.mouseMove(panel, end)
        QtTest.QTest.mouseRelease(panel, left, pos=end)
        self.assertEqual(panel._selected_keys, {a, c})
        QtTest.QTest.keyClick(panel, QtCore.Qt.Key.Key_Escape)
        self.assertEqual(panel._selected_keys, set())
        entries, first, scale, _ = panel._layout()
        row = next(rect for kind, rect, _, _ in entries if kind == 'row')
        bar = QtCore.QPoint(round(panel._label_width + (10 - first) * scale), round(row.center().y()))
        QtTest.QTest.mouseClick(panel, left, pos=bar)
        self.assertTrue(panel._selected_bars)
        QtTest.QTest.mouseClick(panel, left, pos=self.point(self.layer, 3))
        self.assertFalse(panel._selected_bars)
        self.assertEqual(panel._selected_keys, {a})
        QtTest.QTest.mouseClick(panel, left, pos=bar)
        self.assertFalse(panel._selected_keys)
        self.assertTrue(panel._selected_bars)

    def test_move_multiple_layers_preserves_keys_and_undo(self):
        left = QtCore.Qt.MouseButton.LeftButton
        ctrl = QtCore.Qt.KeyboardModifier.ControlModifier
        panel = self.panel
        key = self.layer.parm('tx').keyframes()[0]
        key.setExpression('bezier()', hou.exprLanguage.Hscript)
        key.setSlope(2.5)
        key.setInSlope(-1.5)
        key.setAccel(.3)
        key.setInAccel(.6)
        self.layer.parm('tx').setKeyframe(key)
        panel.refresh()
        QtTest.QTest.mouseClick(panel, left, pos=self.point(self.layer, 3))
        QtTest.QTest.mouseClick(panel, left, ctrl, self.point(self.other, 7))
        hou.undos.clear()
        QtTest.QTest.mousePress(panel, left, pos=self.point(self.layer, 3))
        QtTest.QTest.mouseMove(panel, self.point(self.layer, 8))
        self.assertEqual([k.frame() for k in self.layer.parm('tx').keyframes()], [3, 15])
        QtTest.QTest.mouseRelease(panel, left, pos=self.point(self.layer, 8))
        self.assertEqual([k.frame() for k in self.layer.parm('tx').keyframes()], [8, 15])
        self.assertEqual([k.frame() for k in self.other.parm('tx').keyframes()], [12, 18])
        moved = self.layer.parm('tx').keyframes()[0]
        self.assertEqual((moved.value(), moved.slope(), moved.inSlope(), moved.accel(), moved.inAccel(),
                          moved.expression(), moved.isSlopeTied(), moved.isAccelTied()),
                         (key.value(), key.slope(), key.inSlope(), key.accel(), key.inAccel(),
                          key.expression(), key.isSlopeTied(), key.isAccelTied()))
        hou.undos.performUndo()
        self.assertEqual([k.frame() for k in self.layer.parm('tx').keyframes()], [3, 15])
        self.assertEqual([k.frame() for k in self.other.parm('tx').keyframes()], [7, 18])

    def test_add_and_delete_keys_and_undo(self):
        panel = self.panel
        left = QtCore.Qt.MouseButton.LeftButton
        before = self.layer.parm('tx').evalAtFrame(10)
        hou.undos.clear()
        QtTest.QTest.mouseClick(panel, left, QtCore.Qt.KeyboardModifier.AltModifier, self.point(self.layer, 10))
        self.assertAlmostEqual(self.layer.parm('tx').evalAtFrame(10), before)
        self.assertEqual([k.frame() for k in self.layer.parm('tx').keyframes()], [3, 10, 15])
        self.assertFalse(self.layer.parm('ty').keyframes())
        hou.undos.performUndo()
        self.assertEqual([k.frame() for k in self.layer.parm('tx').keyframes()], [3, 15])
        panel.refresh()
        QtTest.QTest.mouseClick(panel, left, pos=self.point(self.layer, 3))
        hou.undos.clear()
        QtTest.QTest.keyClick(panel, QtCore.Qt.Key.Key_Delete)
        self.assertEqual([k.frame() for k in self.layer.parm('tx').keyframes()], [15])
        self.assertFalse(panel._selected_keys)
        hou.undos.performUndo()
        self.assertEqual([k.frame() for k in self.layer.parm('tx').keyframes()], [3, 15])

    def test_collision_stops_before_unselected_key(self):
        parm = self.layer.parm('tx')
        selection = {(self.layer.sessionId(), 3.0)}
        self.assertEqual(layers.move_keyframes(selection, 12), 11)
        self.assertEqual([(k.frame(), k.value()) for k in parm.keyframes()], [(14, 3), (15, 15)])
        hou.undos.performUndo()
        self.assertEqual(layers.move_keyframes({(self.layer.sessionId(), 15.0)}, -12), -11)
        self.assertEqual([(k.frame(), k.value()) for k in parm.keyframes()], [(3, 3), (4, 15)])

    def test_add_time_curve_key_and_undo(self):
        curve = layers.add_curve(self.host, ('/A',))
        parm = curve.parm('mmv2frame')
        frame = 12
        before = parm.evalAtFrame(frame)
        hou.undos.clear()
        self.panel.refresh()
        QtTest.QTest.mouseClick(self.panel, QtCore.Qt.MouseButton.LeftButton,
                                QtCore.Qt.KeyboardModifier.AltModifier, self.point(curve, frame))
        self.assertIn(frame, [key.frame() for key in parm.keyframes()])
        self.assertAlmostEqual(parm.evalAtFrame(frame), before)
        hou.undos.performUndo()
        self.assertNotIn(frame, [key.frame() for key in parm.keyframes()])


if __name__ == '__main__':
    unittest.main()
