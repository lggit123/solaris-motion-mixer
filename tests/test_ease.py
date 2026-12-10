import unittest
import hou
from motion_mixer_v2 import ease


def bezier(p0, p1, p2, p3, t):
    return (1-t)**3*p0 + 3*(1-t)**2*t*p1 + 3*(1-t)*t*t*p2 + t**3*p3


class EaseTest(unittest.TestCase):
    def setUp(self):
        self.node = hou.node('/obj').createNode('null')
        self.parm = self.node.parm('tx')
        for frame, value in ((1, 0), (25, 10), (49, 20)):
            k = hou.Keyframe()
            k.setFrame(frame)
            k.setValue(value)
            k.setExpression('bezier()', hou.exprLanguage.Hscript)
            k.setSlope(0)
            k.setAccel(.1)
            self.parm.setKeyframe(k)

    def tearDown(self):
        self.node.destroy()

    def test_influence_and_bezier(self):
        keys = self.parm.keyframes()
        ease.apply({self.parm: (keys[0],)}, 'out', 100)
        key = self.parm.keyframes()[0]
        duration = keys[1].time() - keys[0].time()
        self.assertAlmostEqual(key.accel(), duration)
        self.assertAlmostEqual(key.slope(), 0)
        # Next incoming handle is zero; x(t) is monotonic even at 100%.
        for t in (.1, .25, .5, .75, .9):
            x = bezier(keys[0].time(), keys[1].time(), keys[1].time() - .1, keys[1].time(), t)
            expected = bezier(0, 0, 10, 10, t)
            self.assertAlmostEqual(self.parm.evalAtTime(x), expected, places=5)
        self.assertEqual([k.value() for k in self.parm.keyframes()], [0, 10, 20])
        self.assertEqual([k.frame() for k in self.parm.keyframes()], [1, 25, 49])
        self.assertEqual(self.parm.keyframes()[2].asCode(), keys[2].asCode())

    def test_bound_timeline_selection_precedes_animation_editor(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from PySide6 import QtCore, QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        class Timeline(QtCore.QObject):
            selectionChanged = QtCore.Signal()

            def selection_order(self):
                return ()

            def selected_keyframes(self):
                return self.selection

        panel = Timeline()
        panel.selection = {self.parm: (self.parm.keyframes()[0],)}
        editor_selection = {self.parm: (self.parm.keyframes()[1],)}
        editor = SimpleNamespace(type=lambda: hou.paneTabType.ChannelEditor,
                                 graph=lambda: SimpleNamespace(selectedKeyframes=lambda: editor_selection))
        ui = SimpleNamespace(paneTabs=lambda: (editor,), setStatusMessage=Mock())
        strip = ease.EaseStrip()
        self.addCleanup(strip.close)
        strip._bind_timeline(panel)
        with patch.object(hou, 'ui', ui, create=True), patch.object(strip, '_find_timeline'), \
                patch.object(ease, 'apply') as apply:
            strip.apply_selected('out')
            apply.assert_called_with(panel.selection, 'out', strip.fields['out'].value())
            self.assertEqual(ui.setStatusMessage.call_args.args[0], ease.tr('ease_target_timeline'))
            panel.selection = {}
            strip.apply_selected('out')
            apply.assert_called_with(editor_selection, 'out', strip.fields['out'].value())
            self.assertEqual(ui.setStatusMessage.call_args.args[0], ease.tr('ease_target_editor'))
        self.assertIsNotNone(app)

    def test_sides_and_ends(self):
        keys = self.parm.keyframes()
        ease.apply({self.parm: (keys[0], keys[1], keys[2])}, 'both', 50)
        result = self.parm.keyframes()
        self.assertAlmostEqual(result[0].accel(), .5)
        self.assertAlmostEqual((result[1].accel() if result[1].isAccelTied() else result[1].inAccel()), .5)
        self.assertAlmostEqual(result[1].accel(), .5)
        self.assertAlmostEqual(result[2].inAccel(), .5)
        self.assertEqual(ease.apply({}, 'in', 50), 0)

    def test_string_keys_are_ignored(self):
        templates = self.node.parmTemplateGroup()
        templates.append(hou.StringParmTemplate('text', 'Text', 1))
        self.node.setParmTemplateGroup(templates)
        parm = self.node.parm('text')
        for frame, value in ((1, 'first'), (25, 'second')):
            key = hou.StringKeyframe()
            key.setFrame(frame)
            key.setExpression(repr(value), hou.exprLanguage.Python)
            parm.setKeyframe(key)
        before = [key.asCode() for key in parm.keyframes()]
        self.assertEqual(ease.apply({parm: parm.keyframes()}, 'both', 50), 0)
        self.assertEqual([key.asCode() for key in parm.keyframes()], before)

    def test_in_only_keeps_other_side(self):
        keys = self.parm.keyframes()
        ease.apply({self.parm: (keys[1],)}, 'in', 25)
        result = self.parm.keyframes()
        self.assertAlmostEqual(result[1].inAccel(), .25)
        self.assertAlmostEqual(result[1].accel(), .1)
        self.assertEqual(result[2].asCode(), keys[2].asCode())

    def test_neighbour_handles_preserve_slopes_and_values(self):
        for expression, accel in (('bezier()', 0), ('linear()', .2), ('bezier()', .2)):
            with self.subTest(expression=expression, accel=accel):
                for i, key in enumerate(self.parm.keyframes()):
                    key.setExpression(expression, hou.exprLanguage.Hscript)
                    key.setSlope(2 + i)
                    key.setInSlope(3 + i)
                    key.setAccel(accel)
                    key.setInAccel(accel)
                    self.parm.setKeyframe(key)
                before = self.parm.keyframes()
                ease.apply({self.parm: (before[1],)}, 'both', 100)
                after = self.parm.keyframes()
                expected = 1 / 3 if expression != 'bezier()' or accel == 0 else accel
                self.assertAlmostEqual(after[0].accel(), expected)
                self.assertAlmostEqual(after[2].accel() if after[2].isAccelTied() else after[2].inAccel(), expected)
                self.assertAlmostEqual(after[0].slope(), before[0].slope())
                self.assertAlmostEqual(after[2].slope() if after[2].isSlopeTied() else after[2].inSlope(),
                                       before[2].slope() if before[2].isSlopeTied() else before[2].inSlope())
                self.assertEqual([(k.frame(), k.value()) for k in after],
                                 [(k.frame(), k.value()) for k in before])

    def test_zero_handle_stays_on_other_side(self):
        for side in ('in', 'out'):
            keys = self.parm.keyframes()
            key = keys[1]
            key.setAccel(0)
            key.unsetInAccel()
            self.parm.setKeyframe(key)
            ease.apply({self.parm: (self.parm.keyframes()[1],)}, side, 100)
            key = self.parm.keyframes()[1]
            self.assertFalse(key.isAccelTied())
            self.assertAlmostEqual(key.inAccel() if side == 'in' else key.accel(), 1)
            self.assertLess(key.accel() if side == 'in' else key.inAccel(), 1e-10)

    def test_repeated_apply_uses_current_selection_and_one_undo_each(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6 import QtCore, QtTest, QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        strip = ease.EaseStrip()
        self.addCleanup(strip.close)
        strip.show()
        selected = [0]
        graph = SimpleNamespace(selectedKeyframes=lambda: {self.parm: (self.parm.keyframes()[selected[0]],)})
        editor = SimpleNamespace(type=lambda: hou.paneTabType.ChannelEditor, graph=lambda: graph)
        strip.fields['out'].setValue(75)
        button = strip.findChildren(QtWidgets.QPushButton)[2]
        with patch.object(hou, 'ui', SimpleNamespace(paneTabs=lambda: (editor,), setStatusMessage=lambda *args, **kwargs: None), create=True):
            hou.undos.clear()
            QtTest.QTest.mouseClick(button, QtCore.Qt.MouseButton.LeftButton)
            self.assertEqual(len(hou.undos.undoLabels()), 1)
            self.assertAlmostEqual(self.parm.keyframes()[0].accel(), .75)
            selected[0] = 1
            QtTest.QTest.mouseClick(button, QtCore.Qt.MouseButton.LeftButton)
            self.assertEqual(len(hou.undos.undoLabels()), 2)
            self.assertAlmostEqual(self.parm.keyframes()[1].accel(), .75)
        self.assertIsNone(app.activeModalWidget())
        second = ease.EaseStrip()
        self.addCleanup(second.close)
        self.assertEqual(second.fields['out'].value(), 75)

    def test_strip_disconnects_on_hide_close_and_destruction(self):
        import shiboken6
        from PySide6 import QtCore, QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        class Timeline(QtCore.QObject):
            selectionChanged = QtCore.Signal()

            def selection_order(self):
                return ('A',)

        timeline = Timeline()
        strip = ease.EaseStrip()
        strip.show()
        strip._bind_timeline(timeline)
        connections = strip._connections
        self.assertTrue(all(connections))
        strip.hide()
        self.assertEqual(connections, [None, None])
        timeline.selectionChanged.emit()
        strip.show()
        strip._bind_timeline(timeline)
        self.assertTrue(all(connections))
        strip.close()
        self.assertEqual(connections, [None, None])
        strip.show()
        strip._bind_timeline(timeline)
        shiboken6.delete(strip)
        self.assertEqual(connections, [None, None])
        timeline.selectionChanged.emit()
        app.processEvents()

    def test_offset_enter_executes_once_and_persists(self):
        from unittest.mock import patch
        from PySide6 import QtCore, QtTest, QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        strip = ease.EaseStrip()
        self.addCleanup(strip.close)
        strip.show()
        field = strip.offset
        field.setFocus()
        field.selectAll()
        QtTest.QTest.keyClicks(field.lineEdit(), '-7')
        with patch.object(strip, 'offset_selected') as execute:
            QtTest.QTest.keyClick(field.lineEdit(), QtCore.Qt.Key.Key_Return)
            execute.assert_called_once_with()
        self.assertEqual(field.value(), -7)
        second = ease.EaseStrip()
        self.addCleanup(second.close)
        self.assertEqual(second.offset.value(), -7)
        self.assertIsNone(app.activeModalWidget())

    def test_each_strip_button_uses_its_field(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6 import QtCore, QtTest, QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        strip = ease.EaseStrip()
        self.addCleanup(strip.close)
        selection = {self.parm: (self.parm.keyframes()[1],)}
        graph = SimpleNamespace(selectedKeyframes=lambda: selection)
        editor = SimpleNamespace(type=lambda: hou.paneTabType.ChannelEditor, graph=lambda: graph)
        buttons = strip.findChildren(QtWidgets.QPushButton)
        with patch.object(hou, 'ui', SimpleNamespace(paneTabs=lambda: (editor,), setStatusMessage=lambda *args, **kwargs: None), create=True), \
                patch.object(ease, 'apply') as apply:
            for index, side in enumerate(('in', 'both', 'out')):
                strip.fields[side].setValue(10 + index)
                QtTest.QTest.mouseClick(buttons[index], QtCore.Qt.MouseButton.LeftButton)
                apply.assert_called_with(selection, side, 10 + index)
            self.assertEqual(apply.call_count, 3)
        self.assertIsNone(app.activeModalWidget())

    def test_slider_and_field_commit_apply_only_with_selection(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from PySide6 import QtCore, QtTest, QtWidgets
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        strip = ease.EaseStrip()
        self.addCleanup(strip.close)
        strip.show()
        selected = {}
        graph = SimpleNamespace(selectedKeyframes=lambda: selected)
        editor = SimpleNamespace(type=lambda: hou.paneTabType.ChannelEditor, graph=lambda: graph)
        with patch.object(hou, 'ui', SimpleNamespace(paneTabs=lambda: (editor,), setStatusMessage=lambda *args, **kwargs: None), create=True):
            hou.undos.clear()
            strip.sliders['out'].setValue(60)
            strip.sliders['out'].sliderReleased.emit()
            self.assertEqual(len(hou.undos.undoLabels()), 0)
            selected[self.parm] = (self.parm.keyframes()[0],)
            strip.sliders['out'].setValue(75)
            strip.sliders['out'].sliderReleased.emit()
            self.assertEqual(len(hou.undos.undoLabels()), 1)
            self.assertAlmostEqual(self.parm.keyframes()[0].accel(), .75)
            field = strip.fields['out']
            field.setFocus()
            field.selectAll()
            QtTest.QTest.keyClicks(field, '50')
            QtTest.QTest.keyClick(field, QtCore.Qt.Key.Key_Return)
            self.assertEqual(len(hou.undos.undoLabels()), 2)
            self.assertAlmostEqual(self.parm.keyframes()[0].accel(), .5)
            field.selectAll()
            QtTest.QTest.keyClicks(field, '30')
            selected[self.parm] = (self.parm.keyframes()[1],)
            strip.sliders['in'].setFocus()
            app.processEvents()
            self.assertEqual(len(hou.undos.undoLabels()), 2)
            strip.close()
            app.processEvents()
            self.assertEqual(len(hou.undos.undoLabels()), 2)
        self.assertIsNone(app.activeModalWidget())

    def test_strip_target_hint_tracks_timeline_key_selection(self):
        from PySide6 import QtCore, QtWidgets
        from motion_mixer_v2.strings import tr
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        class Timeline(QtCore.QObject):
            selectionChanged = QtCore.Signal()

            def __init__(self):
                super().__init__()
                self._selected_keys = set()

            def selection_order(self):
                return ()

        timeline = Timeline()
        strip = ease.EaseStrip()
        self.addCleanup(strip.close)
        strip._bind_timeline(timeline)
        self.assertEqual(strip.target_label.text(), tr('ease_target_hint_editor'))
        timeline._selected_keys = {(1, 10), (1, 20)}
        timeline.selectionChanged.emit()
        self.assertEqual(strip.target_label.text(), tr('ease_target_hint_timeline', count=2))
