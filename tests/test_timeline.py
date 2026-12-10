from pathlib import Path
import json
import os
import subprocess
import unittest
import tempfile
from scripts.test_assets import asset_path, require_assets
from unittest.mock import patch

import hou
import numpy as np
from pxr import Gf, Usd, UsdGeom

from motion_mixer_v2 import timeline_model as model
from motion_mixer_v2 import timeline_gestures as gestures
from motion_mixer_v2.strings import tr


EVIDENCE = Path(os.environ.get('MMV2_TIMELINE_SCRATCH', tempfile.gettempdir()))


def xform_values(stage, paths):
    values = []
    structure = []
    for path in paths:
        xf = UsdGeom.Xformable(stage.GetPrimAtPath(path))
        structure.append((path, tuple(xf.GetXformOpOrderAttr().Get() or ())))
        for op in xf.GetOrderedXformOps():
            attr = op.GetAttr()
            structure.append((str(attr.GetPath()), tuple(attr.GetTimeSamples())))
            for frame in range(337):
                value = attr.Get(frame)
                if isinstance(value, (Gf.Quatd, Gf.Quatf, Gf.Quath)):
                    values.extend((value.GetReal(), *value.GetImaginary()))
                else:
                    values.extend(np.asarray(value).reshape(-1))
    return tuple(structure), np.asarray(values)


class TimelineModelTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'timeline_test')
        self.source = self.network.createNode('pythonscript', 'source')
        self.source.parm('python').set('''from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Good', '/Other'):
    op = UsdGeom.Xform.Define(stage, path).AddRotateZOp()
    op.Set(0., 1)
    op.Set(90., 25)
matrix = Gf.Matrix4d(1)
matrix[0, 1] = .5
op = UsdGeom.Xform.Define(stage, '/Sheared').AddTransformOp()
op.Set(matrix, 1)
op.Set(matrix, 25)
''')
        self.retime = self.network.createNode('mmv2_motion_retime', 'first')
        self.retime.setInput(0, self.source)
        self.retime.parm('outputrangemode').set(1)
        self.retime.parmTuple('outputrange').deleteAllKeyframes()
        self.retime.parmTuple('outputrange').set((0, 336))
        self.retime.parm('rows').set(1)
        self.retime.parm('target1').set('/Good')
        self.retime.parm('duration1').set(24)

    def tearDown(self):
        with hou.undos.disabler():
            self.network.destroy()

    def test_collect_reads_motion_once_for_multiple_rows(self):
        self.retime.parm('rows').set(2)
        self.retime.parm('target2').set('/Other')
        with patch.object(model, 'read_motion', wraps=model.read_motion) as read:
            sections = model.collect(self.retime, upstream=False)
        self.assertEqual([row.paths for row in sections[0].rows], [('/Good',), ('/Other',)])
        self.assertEqual(read.call_count, 1)

    def test_panel_shows_only_the_network_selected_retime(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        second = self.network.createNode('mmv2_motion_retime', 'second')
        second.setInput(0, self.retime)
        merge = self.network.createNode('mmv2_final_pose_merge' if hou.nodeType(hou.lopNodeTypeCategory(),
                                        'mmv2_final_pose_merge') else 'mm_stage_merge', 'merge')
        merge.setInput(0, second)
        merge.setInput(1, self.retime)
        merge.setDisplayFlag(True)
        panel = TimelinePanel()
        self.addCleanup(panel.dispose)
        panel.set_context_node(self.network)

        def shown():
            for _ in range(4):
                app.processEvents()
            return tuple(section.path for section in panel._display.sections)

        self.assertEqual(shown(), ())
        parms = {node.path(): [p.evalAsString() for p in node.parms()] for node in (self.retime, second)}
        for node in (self.retime, second):
            for child in self.network.children():
                child.setSelected(False)
            node.setSelected(True)
            self.assertEqual(shown(), (node.path(),))
        self.retime.setSelected(True)
        self.retime.setCurrent(True, clear_all_selected=False)
        self.assertEqual(shown(), (self.retime.path(),))
        for child in self.network.children():
            child.setSelected(False)
        merge.setSelected(True)
        self.assertEqual(shown(), ())
        self.assertEqual({node.path(): [p.evalAsString() for p in node.parms()]
                          for node in (self.retime, second)}, parms)
        merge.setSelected(False)
        second.setDisplayFlag(True)
        self.assertEqual(shown(), (second.path(),))

    def test_sop_modify_networks_do_not_enter_sop_or_vop_contexts(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        upstream = self.network.createNode('sopmodify', 'upstream_sop')
        downstream = self.network.createNode('sopmodify', 'downstream_sop')
        for node in (upstream, downstream):
            node.allowEditingOfContents()
            sop = node.node('modify').createNode('attribvop')
            self.assertTrue(sop.children())
            sop.setDisplayFlag(True)
            self.assertEqual(model.dependency_nodes(sop), ())
            lop = node.createNode('attribvop')
            self.assertEqual(model.dependency_nodes(lop), (lop,))
        upstream.setInput(0, self.source)
        self.retime.setInput(0, upstream)
        downstream.setInput(0, self.retime)
        downstream.setDisplayFlag(True)
        self.retime.setSelected(True, clear_all_selected=True)
        self.assertEqual(model.retime_nodes(downstream), (self.retime,))
        self.assertEqual(tuple(section.path for section in model.collect(downstream)), (self.retime.path(),))
        self.assertTrue(all(node.type().category() == hou.lopNodeTypeCategory()
                            for node in model.dependency_nodes(downstream)))
        panel = TimelinePanel(context=self.network)
        self.addCleanup(panel.dispose)
        panel.refresh()
        self.assertEqual(panel._display.sections[0].path, self.retime.path())
        self.assertEqual(panel._display.sections[0].rows[0].target, '/Good')

    def test_refresh_failure_preserves_display_and_retries_on_change(self):
        import contextlib
        import io
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        previous = panel._display
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), patch.object(panel, '_refresh_range', side_effect=RuntimeError('forced failure')):
            panel.refresh()
        self.assertEqual(panel._display, previous)
        self.assertFalse(panel._notice.isHidden())
        self.assertIn('forced failure', panel._notice.text())
        self.assertIn('RuntimeError: forced failure', stderr.getvalue())
        self.retime.parm('start1').set(17)
        for _ in range(4):
            TimelineModelTest.qt_app.processEvents()
        self.assertEqual(panel._display.sections[0].rows[0].start, 17)
        self.assertTrue(panel._notice.isHidden())

    def test_refresh_waits_for_python_cook_to_finish(self):
        from PySide6 import QtTest, QtWidgets
        from motion_mixer_v2.cook_guard import guarded_cook
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        with patch.object(model, 'collect', wraps=model.collect) as collect:
            @guarded_cook
            def cook():
                with patch.object(hou.LopNode, 'stage', side_effect=AssertionError('stage during cook')):
                    panel.refresh()
                    QtTest.QTest.qWait(30)
                    self.assertEqual(collect.call_count, 0)
            cook()
            QtTest.QTest.qWait(50)
            self.assertEqual(collect.call_count, 1)

    def test_recursion_error_retries_once_and_remains_visible(self):
        from PySide6 import QtTest, QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        errors = ['Infinite recursion in evaluation.']
        with patch.object(hou.LopNode, 'errors', side_effect=lambda: tuple(errors)), \
             patch.object(hou.LopNode, 'cook') as cook:
            panel.refresh()
            panel._active = False
            QtTest.QTest.qWait(20)
            self.assertEqual(cook.call_count, 0)
            panel._active = True
            panel.refresh()
            panel.refresh()
            QtTest.QTest.qWait(50)
            self.assertEqual(cook.call_count, 1)
            self.assertIn(errors[0], panel._display.sections[0].errors)
            errors.clear()
            panel.refresh()
            errors.append('Infinite recursion in evaluation.')
            panel.refresh()
            QtTest.QTest.qWait(50)
            self.assertEqual(cook.call_count, 2)

    def test_network_order_includes_root_and_deduplicates_shared_input(self):
        second = self.network.createNode('mmv2_motion_retime', 'second')
        second.setInput(0, self.retime)
        branch = self.network.createNode('merge', 'branches')
        branch.setInput(0, second)
        branch.setInput(1, self.retime)
        self.assertEqual(model.retime_nodes(second), (self.retime, second))
        self.assertEqual(model.retime_nodes(branch), (self.retime, second))
        self.assertEqual(tuple(s.path for s in model.collect(second)),
                         (self.retime.path(), second.path()))
        second.setDisplayFlag(True)
        self.assertEqual(tuple(s.path for s in model.collect(self.network)),
                         (self.retime.path(), second.path()))

    def test_each_painted_label_tracks_its_own_target_after_second_row_edit(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2 import timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/sideL/panel_505x348/geo', '/Product/Other'):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateXOp()
    op.Set(0., 1)
    op.Set(24., 25)
''')
        target = '/Product/sideL/panel_505x348/geo'
        self.retime.parm('rows').set(2)
        self.retime.setParms({'target1': '/Product/**', 'target2': '/Product/**', 'duration2': 24})
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 300)
        panel.show()
        app.processEvents()
        self.retime.parm('target2').set(target)
        app.processEvents()
        for language in ('en', 'zh'):
            with self.subTest(language=language), patch.dict(os.environ, MOTION_MIXER_V2_LANG=language):
                with patch.object(timeline_panel, 'tr', wraps=tr) as translated:
                    panel.grab()
                targets = [(call.kwargs['index'], call.kwargs['target'])
                           for call in translated.call_args_list if call.args == ('row',)]
                self.assertEqual(targets, [(2, 'geo'), (1, '/Product/**')])
                self.assertEqual(tuple(row.target for row in panel._display.sections[0].rows),
                                 ('/Product/**', target))
                self.assertFalse(panel._display.sections[0].errors)
                self.assertEqual(self.retime.evalParm('target2'), target)

    def test_errors_retain_paths_and_rows_without_partial_output(self):
        source_before = self.source.stage().ExportToString()
        self.assertIsNotNone(self.retime.stage())
        self.retime.parm('rows').set(2)
        self.retime.parm('target2').set('/Good')
        self.retime.parm('duration2').set(24)
        self.assertIsNotNone(self.retime.stage(), self.retime.errors())
        self.assertFalse(model.collect(self.retime)[0].errors)
        self.retime.parm('rows').set(1)
        self.retime.parm('target1').set('/Sheared')
        self.assertIsNone(self.retime.stage())
        self.assertIn('/Sheared', '\n'.join(self.retime.errors()))
        section, = model.collect(self.retime)
        self.assertIn('/Sheared', '\n'.join(section.errors))
        self.assertIn('/Sheared', section.error_paths)
        self.assertEqual(self.retime.cachedUserData('mmv2_row_error'),
                         {'key': 'sheared_matrix', 'paths': ('/Sheared',), 'row_index': None,
                          'message': tr('sheared_matrix', path='/Sheared')})
        self.assertFalse([p for p in section.error_paths if hou.node(p) is not None], section.error_paths)
        self.assertEqual(len(section.rows), 1)
        self.assertEqual(self.source.stage().ExportToString(), source_before)

        downstream = self.network.createNode('mmv2_motion_retime', 'downstream')
        downstream.setInput(0, self.retime)
        downstream.parm('rows').set(1)
        downstream.parm('target1').set('/Good')
        downstream.parm('duration1').set(24)
        first, second = model.collect(downstream)
        self.assertIn('/Sheared', first.error_paths)
        self.assertIn('/Sheared', second.error_paths)
        self.assertEqual(len(second.rows), 1)

    def test_upstream_merge_error_paths_reach_retime_section(self):
        merge = self.network.createNode('mm_stage_merge')
        merge.setInput(0, self.source)
        merge.setInput(1, self.source)
        self.retime.setInput(0, merge)
        section, = model.collect(self.retime, upstream=False)
        self.assertIn('/Sheared', section.error_paths)
        self.assertEqual(merge.cachedUserData('mmv2_row_error')['paths'], ('/Sheared',))

    def test_foreign_node_error_paths_reach_retime_section(self):
        self.source.parm('python').set("raise hou.NodeError('Bad prim /World/Thing')")
        section, = model.collect(self.retime, upstream=False)
        self.assertIn('/World/Thing', section.error_paths)

    def test_retime_structured_error_does_not_use_foreign_fallback(self):
        self.retime.parm('target1').set('/Missing')
        with patch.object(model, '_foreign_error_paths', create=True) as fallback:
            section, = model.collect(self.retime, upstream=False)
        self.assertEqual(section.error_paths, ('/Missing',))
        fallback.assert_not_called()

    def test_error_paths_follow_the_active_branch_and_clear(self):
        bad = self.network.createNode('mmv2_motion_retime', 'bad_branch')
        bad.setInput(0, self.source)
        bad.parm('rows').set(1)
        bad.setParms({'target1': '/Missing', 'duration1': 24})
        self.assertIsNone(bad.stage())
        switch = self.network.createNode('switch')
        switch.setInput(0, self.source)
        switch.setInput(1, bad)
        downstream = self.network.createNode('mmv2_motion_retime', 'after_switch')
        downstream.setInput(0, switch)
        switch.parm('input').set(0)
        self.assertEqual(model.collect(downstream, upstream=False)[0].error_paths, ())
        downstream.parm('rows').set(1)
        downstream.setParms({'target1': '/MissingOther', 'duration1': 24})
        self.assertEqual(model.collect(downstream, upstream=False)[0].error_paths, ('/MissingOther',))
        downstream.parm('target1').set('/Good')
        switch.parm('input').set(1)
        self.assertEqual(model.collect(downstream, upstream=False)[0].error_paths, ('/Missing',))
        switch.parm('input').set(0)
        self.assertEqual(model.collect(downstream, upstream=False)[0].error_paths, ())
        self.assertIsNone(downstream.cachedUserData('mmv2_row_error'))

    def test_invalid_timing_records_the_row_index(self):
        self.retime.parm('duration1').set(0)
        self.assertIsNone(self.retime.stage())
        error = self.retime.cachedUserData('mmv2_row_error')
        self.assertEqual((error['key'], error['row_index'], error['paths']),
                         ('timing_positive', 1, ()))

    def test_layer_key_click_routing(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        for frame in (10, 40):
            key = hou.Keyframe()
            key.setFrame(frame)
            key.setValue(frame)
            layer.parm('tx').setKeyframe(key)
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1200, 500)
        panel._view = (0, 100)
        panel.show()
        app.processEvents()
        def point(frame, dy=0):
            entries, first, scale, _ = panel._layout()
            rect = next(rect for kind, rect, _, value in entries if kind == 'layer' and value.node_id == layer.sessionId())
            return QtCore.QPoint(round(panel._label_width + (frame - first) * scale), round(rect.center().y() + dy))
        left = QtCore.Qt.MouseButton.LeftButton
        with patch.object(layers, 'select', wraps=layers.select) as select:
            QtTest.QTest.mouseClick(panel, left, pos=point(10))
            self.assertEqual(select.call_args.args[0], layer)
            self.assertEqual(panel._selected_keys, {(layer.sessionId(), 10.0)})
            with patch.object(layers, 'collision_deltas', wraps=layers.collision_deltas) as collisions:
                QtTest.QTest.mousePress(panel, left, pos=point(10))
                QtTest.QTest.mouseMove(panel, point(15))
                QtTest.QTest.mouseMove(panel, point(20))
                self.assertEqual(collisions.call_count, 1)
                QtTest.QTest.keyClick(panel, QtCore.Qt.Key.Key_Escape)
            QtTest.QTest.mouseClick(panel, left, QtCore.Qt.KeyboardModifier.ControlModifier, point(10))
            self.assertFalse(panel._selected_keys)
            QtTest.QTest.mouseClick(panel, left, pos=point(10))
            QtTest.QTest.mousePress(panel, left, pos=point(20, -8))
            self.assertFalse(panel._selected_keys)
            self.assertEqual(select.call_args.args[0], layer)
            QtTest.QTest.mouseMove(panel, point(20, -8) + QtCore.QPoint(1, 0))
            self.assertNotIsInstance(panel._gesture, gestures.Band)
            QtTest.QTest.mouseMove(panel, point(20, -8) + QtCore.QPoint(QtWidgets.QApplication.startDragDistance() + 2, 0))
            self.assertIsInstance(panel._gesture, gestures.Band)
            QtTest.QTest.mouseRelease(panel, left, pos=point(30, -8))
            QtTest.QTest.mouseDClick(panel, left, pos=point(30))
            self.assertNotIn(30, [key.frame() for key in layer.parm('tx').keyframes()])
            QtTest.QTest.mouseClick(panel, left, QtCore.Qt.KeyboardModifier.AltModifier, point(30))
            self.assertIn(30, [key.frame() for key in layer.parm('tx').keyframes()])
            hou.setFrame(1)
            QtTest.QTest.mouseDClick(panel, left, pos=point(40))
            self.assertEqual(hou.frame(), 40)

    def test_layer_release_during_activation_does_not_start_a_band(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1200, 500)
        panel.show()
        app.processEvents()
        rect = next(rect for kind, rect, _, value in panel._layout()[0]
                    if kind == 'layer' and value.node_id == layer.sessionId())
        point = QtCore.QPoint(panel._label_width + 40, round(rect.center().y()) - 8)
        left = QtCore.Qt.MouseButton.LeftButton
        def activate(inner):
            QtTest.QTest.mouseRelease(panel, left, pos=point)
            app.processEvents()
        with patch.object(panel, '_activate_layer', side_effect=activate) as activation:
            QtTest.QTest.mousePress(panel, left, pos=point)
            self.assertEqual(panel._display.current_layer, layer.sessionId())
            panel.refresh()
            self.assertEqual(panel._display.current_layer, layer.sessionId())
            activation.assert_not_called()
            QtTest.QTest.mouseRelease(panel, left, pos=point)
            activation.assert_called_once_with(layer)
        QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(30, 0))
        self.assertNotIsInstance(panel._gesture, gestures.Band)

    def test_rapid_layer_clicks_and_double_click_leave_no_gesture(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        first = layers.add(self.retime, ('/Good',))
        second = layers.add(self.retime, ('/Other',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 400)
        panel.show()
        app.processEvents()
        def point(layer):
            rect = next(rect for kind, rect, _, value in panel._layout()[0]
                        if kind == 'layer' and value.node_id == layer.sessionId())
            return QtCore.QPoint(panel._label_width + 40, round(rect.center().y()) - 8)
        left = QtCore.Qt.MouseButton.LeftButton
        for layer in (first, second, first, second):
            QtTest.QTest.mouseClick(panel, left, pos=point(layer))
        QtTest.QTest.mouseDClick(panel, left, pos=point(second))
        QtTest.QTest.mouseRelease(panel, left, pos=point(second))
        QtTest.QTest.mouseMove(panel, point(first))
        self.assertNotIsInstance(panel._gesture, gestures.Band)
        self.assertIsInstance(panel._gesture, gestures.Idle)
        self.assertTrue(second.isCurrent())

    def test_layer_click_wins_over_stale_viewer_selection(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        first = layers.add(self.retime, ('/Good',))
        second = layers.add(self.retime, ('/Other',))
        second.parm('primpattern').set('/O*')
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 400)
        panel.show()
        app.processEvents()

        class Viewer:
            node = first
            selected = ('/Good',)
            def pwd(self): return self.node.parent()
            def setPwd(self, node): pass
            def currentNode(self): return self.node
            def currentSceneGraphSelection(self): return self.selected
            def setCurrentSceneGraphSelection(self, paths): self.selected = tuple(paths)

        viewer = Viewer()
        panel._layer_viewer = (viewer, self.network)
        self.addCleanup(setattr, panel, '_layer_viewer', None)
        def select(node, viewer=None):
            viewer.node = node  # simulate selection arriving late
            viewer.selected = tuple(str(p) for p in hou.LopSelectionRule(node.evalParm('primpattern')).expandedPaths(lopnode=node.input(0)))
        def point(layer):
            rect = next(rect for kind, rect, _, value in panel._layout()[0]
                        if kind == 'layer' and value.node_id == layer.sessionId())
            return QtCore.QPoint(panel._label_width + 40, round(rect.center().y()) - 8)
        with patch.object(hou, 'isUIAvailable', return_value=True), \
                patch.object(layers, 'select', side_effect=select):
            for layer, paths in ((second, ('/Other',)), (first, ('/Good',)),
                                 (second, ('/Other',)), (first, ('/Good',))):
                QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point(layer))
                self.assertEqual(viewer.node, layer)
                self.assertEqual(viewer.selected, paths)
                self.assertEqual(panel._display.current_layer, layer.sessionId())
            viewer.selected = ('/Other',)
            panel._sync_layer_viewer()
            panel.refresh()
            self.assertEqual(viewer.node, second)
            layers.add(self.retime, ('/Other',))
            viewer.selected = ('/Good',)
            panel._sync_layer_viewer()
            panel.refresh()
            self.assertEqual(viewer.node, first)
            viewer.selected = ('/Other',)
            panel._sync_layer_viewer()
            panel.refresh()
            self.assertEqual(viewer.node, first)
            self.assertIsNone(panel._display.current_layer)
            viewer.selected = ('/Good',)
            panel.refresh()
            viewer.node = None
            panel._gesture = gestures.Pending("left", (0, 0), gestures.Hit("layer", layer=first.sessionId()), "layer", panel._gesture_context())
            panel._sync_layer_viewer()
            panel._gesture = gestures.Idle()
            self.assertEqual(viewer.node, first)
            self.assertEqual(viewer.selected, ('/Good',))
            panel.dispose()

    def test_lost_release_does_not_swallow_next_layer_press(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        first = layers.add(self.retime, ('/Good',))
        second = layers.add(self.retime, ('/Other',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 400)
        panel.show()
        app.processEvents()
        def point(layer):
            rect = next(rect for kind, rect, _, value in panel._layout()[0]
                        if kind == 'layer' and value.node_id == layer.sessionId())
            return QtCore.QPoint(panel._label_width + 40, round(rect.center().y()) - 8)
        left = QtCore.Qt.MouseButton.LeftButton
        QtTest.QTest.mousePress(panel, left, pos=point(first))
        # Release elsewhere, without a move or focus event on the panel.
        QtTest.QTest.mouseRelease(QtWidgets.QWidget(), left)
        QtTest.QTest.mouseClick(panel, left, pos=point(second))
        self.assertTrue(second.isCurrent())

    def test_lost_release_same_layer_activates_without_drag(self):
        from PySide6 import QtCore, QtGui, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(900, 400)
        panel.show()
        app.processEvents()
        rect = next(rect for kind, rect, _, value in panel._layout()[0]
                    if kind == 'layer' and value.node_id == layer.sessionId())
        point = QtCore.QPoint(panel._label_width + 40, round(rect.center().y()) - 8)
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
        move = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseMove, QtCore.QPointF(point),
                                 QtCore.QPointF(panel.mapToGlobal(point)), QtCore.Qt.MouseButton.NoButton,
                                 QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier)
        app.sendEvent(panel, move)
        self.assertTrue(layer.isCurrent())
        self.assertIsInstance(panel._gesture, gestures.Idle)
        with patch.object(panel, '_activate_layer') as activation:
            QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            moved = point + QtCore.QPoint(30, 0)
            drag = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseMove, QtCore.QPointF(moved),
                                     QtCore.QPointF(panel.mapToGlobal(moved)), QtCore.Qt.MouseButton.NoButton,
                                     QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier)
            app.sendEvent(panel, drag)
            app.sendEvent(panel, move)
            activation.assert_not_called()

    def test_select_layer_resolves_patterns_and_preserves_empty_selection(self):
        from motion_mixer_v2 import layers
        from types import SimpleNamespace
        layer = layers.add(self.retime, ('/Good',))
        selected = []
        viewer = SimpleNamespace(setPwd=lambda node: None, setCurrentNode=lambda node: None,
                                 setCurrentSceneGraphSelection=lambda paths: selected.append(paths),
                                 setCurrentState=lambda state: None, enterCurrentNodeState=lambda: None)
        with patch.object(hou, 'isUIAvailable', return_value=True), patch.object(layers, 'scope'):
            layer.parm('primpattern').set('/G*')
            layers.select(layer, viewer=viewer)
            self.assertEqual(selected, [('/Good',)])
            layer.parm('primpattern').set('%type:Xform & /G*')
            layers.select(layer, viewer=viewer)
            self.assertEqual(selected[-1], ('/Good',))
            layer.parm('primpattern').set('/Missing*')
            layers.select(layer, viewer=viewer)
            self.assertEqual(selected, [('/Good',), ('/Good',)])

    def test_layer_band_lost_release_and_cancelled_alt_click(self):
        from PySide6 import QtCore, QtGui, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        scroll = QtWidgets.QScrollArea()
        panel = timeline_panel.TimelinePanel(root=self.retime)
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        scroll._filter = timeline_panel.PlaybarKeyFilter(scroll, panel)
        self.addCleanup(scroll.close)
        self.addCleanup(panel.close)
        def remove_filter():
            for widget in scroll._filter.widgets:
                widget.removeEventFilter(scroll._filter)
        self.addCleanup(remove_filter)
        scroll.resize(900, 300)
        scroll.show()
        app.processEvents()
        rect = next(rect for kind, rect, _, value in panel._layout()[0]
                    if kind == 'layer' and value.node_id == layer.sessionId())
        start = QtCore.QPoint(panel._label_width + 40, round(rect.center().y()) - 8)
        top = QtCore.QPoint(start.x() + 30, 7)
        left = QtCore.Qt.MouseButton.LeftButton
        QtTest.QTest.mousePress(panel, left, pos=start)
        QtTest.QTest.mouseMove(panel, top)
        self.assertIsInstance(panel._gesture, gestures.Band)
        QtTest.QTest.mouseRelease(scroll.viewport(), left, pos=top)
        move = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseMove, QtCore.QPointF(top),
                                 QtCore.QPointF(panel.mapToGlobal(top)), QtCore.Qt.MouseButton.NoButton,
                                 QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier)
        app.sendEvent(panel, move)
        self.assertNotIsInstance(panel._gesture, gestures.Band)
        previous_layer = panel._display.current_layer
        QtTest.QTest.mousePress(panel, left, QtCore.Qt.KeyboardModifier.AltModifier, start)
        QtTest.QTest.keyClick(panel, QtCore.Qt.Key.Key_Escape)
        self.assertEqual(panel._display.current_layer, previous_layer)
        QtTest.QTest.mouseRelease(panel, left, QtCore.Qt.KeyboardModifier.AltModifier, start)
        self.assertFalse(layer.parm('tx').keyframes())

    def test_add_key_release_exception_clears_gesture(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(900, 300)
        panel.show()
        app.processEvents()
        rect = next(rect for kind, rect, _, value in panel._layout()[0]
                    if kind == 'layer' and value.node_id == layer.sessionId())
        point = QtCore.QPoint(panel._label_width + 40, round(rect.center().y()) - 8)
        left = QtCore.Qt.MouseButton.LeftButton
        QtTest.QTest.mousePress(panel, left, QtCore.Qt.KeyboardModifier.AltModifier, point)
        output = StringIO()
        with patch.object(layers, 'add_keyframe', side_effect=RuntimeError('commit failed')), \
                patch.object(hou, 'isUIAvailable', return_value=True), \
                patch.object(hou, 'ui', create=True) as ui, redirect_stderr(output):
            QtTest.QTest.mouseRelease(panel, left, QtCore.Qt.KeyboardModifier.AltModifier, point)
        self.assertIn('commit failed', output.getvalue())
        ui.setStatusMessage.assert_called_once_with('commit failed', severity=hou.severityType.Error)
        self.assertIsInstance(panel._gesture, gestures.Idle)
        self.assertFalse(layer.parm('tx').keyframes())

    def test_layer_transform_edits_do_not_recollect_panel_but_target_and_bypass_do(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        layers.add(self.retime, ('/Other',))
        downstream = self.network.createNode('mmv2_motion_retime', 'downstream')
        downstream.setInput(0, self.retime)
        downstream.parm('outputrangemode').set(1)
        downstream.parmTuple('outputrange').deleteAllKeyframes()
        downstream.parmTuple('outputrange').set((1, 25))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        for _ in range(4):
            app.processEvents()
        with patch.object(model, 'collect', wraps=model.collect) as collect:
            for name in ('tx', 'ry', 'sz'):
                layer.parm(name).set(2.)
                app.processEvents()
            key = hou.Keyframe()
            key.setFrame(1)
            key.setValue(4.)
            layer.parm('tx').setKeyframe(key)
            app.processEvents()
            self.assertEqual(collect.call_count, 0)
            layer.parm('primpattern').set('/Other')
            app.processEvents()
            self.assertGreater(collect.call_count, 0)
            self.assertEqual(panel._display.sections[0].layers[0].paths, ('/Other',))
            collect.reset_mock()
            layers.toggle(layer)
            app.processEvents()
            self.assertGreater(collect.call_count, 0)
            self.assertTrue(panel._display.sections[0].layers[0].bypassed)

    def test_current_layer_channels_return_after_native_edit(self):
        from types import SimpleNamespace
        from PySide6 import QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        curve = layers.add_curve(self.retime, ('/Other',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.show()
        app.processEvents()
        viewer = SimpleNamespace(currentNode=lambda: current, pwd=lambda: self.retime, setPwd=lambda node: None,
                                 currentSceneGraphSelection=lambda: ())
        panel._layer_viewer = (viewer, self.network)
        self.addCleanup(setattr, panel, '_layer_viewer', None)
        for current, name in ((layer, 't'),):
            layers.scope(current)
            current.parmTuple(name)[0].set(3)
            for parm in current.parmTuple(name):
                parm.setScope(False)
            with patch.object(hou.playbar, 'channelList', return_value=SimpleNamespace(parms=lambda: ())):
                panel._on_playbar_event(hou.playbarEvent.ChannelListChanged, hou.frame())
            app.processEvents()
            self.assertTrue(all(parm.isScoped() for parm in current.parmTuple(name)))
        from dataclasses import replace
        panel._display = replace(panel._display, current_layer=curve.sessionId())
        layers.scope(curve)
        curve.parm('mmv2frame').set(3)
        curve.parm('mmv2frame').setScope(False)
        with patch.object(hou.playbar, 'channelList', return_value=SimpleNamespace(parms=lambda: ())):
            panel._on_playbar_event(hou.playbarEvent.ChannelListChanged, hou.frame())
        app.processEvents()
        self.assertTrue(curve.parm('mmv2frame').isScoped())
        layers.scope(layer)
        current = layer
        layer.parm('tx').set(4)
        for parm in layer.parmTuple('t'):
            parm.setScope(False)
        current = curve
        with patch.object(hou.playbar, 'channelList', return_value=SimpleNamespace(parms=lambda: ())):
            panel._on_playbar_event(hou.playbarEvent.ChannelListChanged, hou.frame())
        app.processEvents()
        self.assertFalse(any(parm.isScoped() for parm in layer.parmTuple('t')))

    def test_reordered_curve_keeps_scope_on_identity_through_undo(self):
        from dataclasses import replace
        from PySide6 import QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        owner = model.selection_network(self.retime)
        previous_selection = owner.selection()
        self.addCleanup(owner.setSelection, previous_selection)
        owner.setSelection(('/Good',))
        first = layers.add_curve(self.retime, ('/Good',))
        second = layers.add_curve(self.retime, ('/Other',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.show()
        TimelineModelTest.qt_app.processEvents()
        panel._display = replace(panel._display, current_layer=first.sessionId())
        layers.scope(first)
        hou.undos.clear()
        layers.reorder_curve(self.retime, 1, 2)
        TimelineModelTest.qt_app.processEvents()
        self.assertTrue(first.parm('mmv2frame').isScoped())
        self.assertFalse(second.parm('mmv2frame').isScoped())
        hou.undos.performUndo()
        TimelineModelTest.qt_app.processEvents()
        self.assertTrue(first.parm('mmv2frame').isScoped())
        self.assertFalse(second.parm('mmv2frame').isScoped())
        hou.undos.performRedo()
        TimelineModelTest.qt_app.processEvents()
        self.assertTrue(first.parm('mmv2frame').isScoped())
        self.assertFalse(second.parm('mmv2frame').isScoped())

    def test_activation_restores_channels_after_native_list_change(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from PySide6 import QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        curve = layers.add_curve(self.retime, ('/Other',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.show()
        app.processEvents()
        viewer = SimpleNamespace(currentNode=lambda: layer, pwd=lambda: self.retime,
                                 setPwd=lambda node: None, currentSceneGraphSelection=lambda: ())
        panel._layer_viewer = (viewer, self.network)
        self.addCleanup(setattr, panel, '_layer_viewer', None)
        panel._activate_layer(layer)
        for name in ('t', 'r', 's'):
            for parm in layer.parmTuple(name):
                parm.setScope(parm.name() == 'tz')
        hou.undos.clear()
        with patch.object(hou.playbar, 'channelList', return_value=SimpleNamespace(parms=lambda: (layer.parm('tz'),))):
            panel._on_playbar_event(hou.playbarEvent.ChannelListChanged, hou.frame())
        app.processEvents()
        self.assertTrue(all(parm.isScoped() for name in ('t', 'r', 's') for parm in layer.parmTuple(name)))
        self.assertEqual(hou.undos.undoLabels(), ())
        panel._display = replace(panel._display, current_layer=curve.sessionId())
        panel._activate_layer(curve)
        curve.parm('mmv2frame').setScope(False)
        with patch.object(hou.playbar, 'channelList', return_value=SimpleNamespace(parms=lambda: (layer.parm('tz'),))):
            panel._on_playbar_event(hou.playbarEvent.ChannelListChanged, hou.frame())
        app.processEvents()
        self.assertTrue(curve.parm('mmv2frame').isScoped())
        self.assertEqual(hou.undos.undoLabels(), ())

    def test_layer_frame_refresh_does_not_add_undo(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from PySide6 import QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        layer = layers.add(self.retime, ('/Good',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        viewer = SimpleNamespace(pwd=lambda: self.network, setPwd=lambda node: None,
                                 currentNode=lambda: layer, currentState=lambda: 'xform',
                                 enterCurrentNodeState=lambda: layer.parm('tx').set(3))
        panel._layer_viewer = (viewer, self.network)
        self.addCleanup(setattr, panel, '_layer_viewer', None)
        panel._display = replace(panel._display, current_layer=layer.sessionId())
        hou.undos.clear()
        panel._on_playbar_event(hou.playbarEvent.FrameChanged, 5)
        self.assertEqual(layer.parm('tx').eval(), 3)
        self.assertEqual(hou.undos.undoLabels(), ())

    def test_layer_frame_refresh_waits_for_python_cook(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from PySide6 import QtTest, QtWidgets
        from motion_mixer_v2 import cook_guard, layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        layer = layers.add(self.retime, ('/Good',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        entered = []
        viewer = SimpleNamespace(pwd=lambda: self.network, setPwd=lambda node: None,
                                 currentNode=lambda: layer, currentState=lambda: 'xform',
                                 enterCurrentNodeState=lambda: entered.append(cook_guard.busy()))
        panel._layer_viewer = (viewer, self.network)
        self.addCleanup(setattr, panel, '_layer_viewer', None)
        panel._display = replace(panel._display, current_layer=layer.sessionId())
        cook_guard.guarded_cook(lambda: panel._on_playbar_event(hou.playbarEvent.FrameChanged, 5))()
        self.assertEqual(entered, [])
        QtTest.QTest.qWait(cook_guard.RETRY_MS * 3)
        self.assertEqual(entered, [False])

    def test_layer_viewer_pwd_is_preserved_across_layers_and_restored_on_non_layer_selection(self):
        from PySide6 import QtCore, QtWidgets, QtTest, QtGui
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        first = layers.add(self.retime, ('/Good',))
        second = layers.add(self.retime, ('/Other',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 400)
        panel.show()
        app.processEvents()

        class Viewer:
            def __init__(self, node):
                self.node = node

            def pwd(self):
                return self.node

            def setPwd(self, node):
                self.node = node

            def currentNode(self):
                return None

            def currentSceneGraphSelection(self):
                return model.selected_paths(self.node)

            def setCurrentSceneGraphSelection(self, paths):
                pass

        viewer = Viewer(self.network)

        def select(node, viewer=None):
            viewer.setPwd(node.parent())

        def click(kind, index=0):
            entries = [item for item in panel._layout()[0] if item[0] == kind]
            rect = entries[index][1]
            point = QtCore.QPoint(100, round(rect.center().y()))
            QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            app.processEvents()

        with patch.object(hou, 'isUIAvailable', return_value=True), \
                patch.object(hou, 'ui', __import__('types').SimpleNamespace(paneTabOfType=lambda *a, **k: viewer), create=True), \
                patch.object(layers, 'select', side_effect=select) as selected:
            click('layer', 0)
            self.assertEqual(viewer.pwd(), self.retime.node('layers'))
            click('layer', 1)
            self.assertEqual(viewer.pwd(), self.retime.node('layers'))
            self.assertEqual([call.args[0] for call in selected.call_args_list], [first, second])
            click('row')
            self.assertEqual(viewer.pwd(), self.network)
            self.assertEqual(model.selected_paths(self.retime), ('/Good',))
            click('layer')
            click('header')
            self.assertEqual(viewer.pwd(), self.network)
            click('header')
            click('layer')
            rect = next(item[1] for item in panel._layout()[0] if item[0] == 'row')
            point = QtCore.QPoint(100, round(rect.center().y()))
            event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard,
                                           point, panel.mapToGlobal(point))
            def close_menu():
                popup = QtWidgets.QApplication.activePopupWidget()
                if popup is None:
                    QtCore.QTimer.singleShot(10, close_menu)
                else:
                    popup.close()
            QtCore.QTimer.singleShot(0, close_menu)
            panel.contextMenuEvent(event)
            self.assertEqual(viewer.pwd(), self.network)
            click('layer')
            panel.deactivate()
            self.assertEqual(viewer.pwd(), self.network)

    def test_panel_add_item_uses_inner_viewer_batch_and_keeps_one_undo(self):
        from types import SimpleNamespace
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        panel.resize(1000, 400)
        panel.show()
        app.processEvents()
        viewer = SimpleNamespace(pwd=lambda: self.retime, currentNode=lambda: layer,
                                 currentSceneGraphSelection=lambda: ('/Other', '/Good', '/Sheared', '/Other'),
                                 setPwd=lambda node: None)
        panel._layer_viewer = (viewer, self.network)
        header = next(rect for kind, rect, _, _ in panel._layout()[0] if kind == 'header')
        point = panel._item_add_rect(header).center().toPoint()
        with patch.object(hou, 'isUIAvailable', return_value=True), \
                patch.object(hou, 'ui', create=True) as ui, \
                patch.object(model, 'selected_paths', return_value=('/Good',)), \
                patch.object(QtWidgets.QMessageBox, 'warning') as warning:
            ui.paneTabOfType.return_value = viewer
            hou.undos.clear()
            QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            app.processEvents()
            self.assertEqual(self.retime.evalParm('rows'), 3)
            self.assertEqual([self.retime.evalParm(f'target{i}') for i in (1, 2, 3)],
                             ['/Good', '/Other', '/Sheared'])
            self.assertEqual([self.retime.evalParm(f'duration{i}') for i in (2, 3)], [24, 24])
            ui.setStatusMessage.assert_called_once_with(tr('selection_skipped', paths='/Good, /Other'))
            self.assertEqual(len(hou.undos.undoLabels()), 1)
            self.assertIs(panel._layer_viewer[0], viewer)
            self.assertEqual(panel._display.current_layer, layer.sessionId())
            hou.undos.performUndo()
            self.assertEqual(self.retime.evalParm('rows'), 1)
            hou.undos.performRedo()
            self.assertEqual(self.retime.evalParm('rows'), 3)
            hou.undos.clear()
            header = next(rect for kind, rect, _, _ in panel._layout()[0] if kind == 'header')
            point = panel._item_add_rect(header).center().toPoint()
            QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            self.assertEqual(self.retime.evalParm('rows'), 3)
            self.assertEqual(hou.undos.undoLabels(), ())
            viewer.currentSceneGraphSelection = lambda: ()
            QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
            warning.assert_called_once_with(panel, tr('errors'), tr('no_selection'))
            self.assertEqual(self.retime.evalParm('rows'), 3)
            self.assertIs(panel._layer_viewer[0], viewer)

    def test_panel_add_item_targets_clicked_section_and_live_outer_viewer(self):
        from types import SimpleNamespace
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2 import timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        second = self.network.createNode('mmv2_motion_retime', 'second')
        second.setInput(0, self.retime)
        panels = []
        for node in (self.retime, second):
            panel = timeline_panel.TimelinePanel(root=node)
            self.addCleanup(panel.dispose)
            panel.resize(1000, 400)
            panel.show()
            panels.append(panel)
        app.processEvents()
        viewer = SimpleNamespace(currentSceneGraphSelection=lambda: ('/Other',))
        model.selection_network(self.retime).setSelection(('/Good',))
        with patch.object(hou, 'isUIAvailable', return_value=True), patch.object(hou, 'ui', create=True) as ui:
            ui.paneTabOfType.return_value = viewer
            for panel in panels:
                panel.refresh()
                self.assertEqual(panel._display.selected, ('/Good',))
            headers = [rect for kind, rect, _, _ in panels[0]._layout()[0] if kind == 'header']
            self.assertEqual(len(headers), 1)
            QtTest.QTest.mouseClick(panels[0], QtCore.Qt.MouseButton.LeftButton,
                                   pos=panels[0]._item_add_rect(headers[0]).center().toPoint())
            self.assertEqual(self.retime.evalParm('rows'), 2)
            self.assertEqual(second.evalParm('rows'), 0)
            headers = [rect for kind, rect, _, _ in panels[1]._layout()[0] if kind == 'header']
            self.assertEqual(len(headers), 1)
            QtTest.QTest.mouseClick(panels[1], QtCore.Qt.MouseButton.LeftButton,
                                   pos=panels[1]._item_add_rect(headers[0]).center().toPoint())
            self.assertEqual(second.evalParm('rows'), 1)
            self.assertEqual(second.evalParm('target1'), '/Other')

    def test_group_context_selects_all_descendant_row_paths(self):
        from PySide6 import QtCore, QtGui, QtWidgets
        from motion_mixer_v2 import timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.source.parm('python').set("""from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/A', '/Product/Nested/B', '/Outside'):
    UsdGeom.Xform.Define(stage, path).AddTranslateXOp().Set(1, 1)
""")
        self.retime.parm('rows').set(3)
        self.retime.setParms({'target1': '/Product/A', 'target2': '/Product/Nested/B',
                              'target3': '/Outside', 'duration2': 24, 'duration3': 24})
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        panel.resize(1000, 500)
        panel.show()
        TimelineModelTest.qt_app.processEvents()
        group = next(entry for entry in panel._layout()[0] if entry[0] == 'group' and entry[3].path == '/Product')
        panel._collapsed_rows.add((group[2].node_id, group[3].path, None))
        point = group[1].center().toPoint()
        event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, point, panel.mapToGlobal(point))
        test = self
        class Menu(QtWidgets.QMenu):
            def exec(menu, position):
                test.assertEqual([action.text() for action in menu.actions()],
                                 [tr('select_children'), tr('collapse_all'), tr('collapse_layers')])
                return menu.actions()[0]
        self.retime.parm('start1').set(17)
        with patch.object(QtWidgets, 'QMenu', Menu):
            panel.contextMenuEvent(event)
        self.assertEqual(set(model.selected_paths(self.retime)), {'/Product/A', '/Product/Nested/B'})
        hou.undos.performUndo()
        self.assertNotEqual(self.retime.evalParm('start1'), 17)

    def test_group_collapse_commands_preserve_scope_and_undo(self):
        from PySide6 import QtCore, QtGui, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.source.parm('python').set("""from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/A', '/Product/Nested/B', '/Other/C'):
    UsdGeom.Xform.Define(stage, path).AddTranslateXOp().Set(1, 1)
""")
        self.retime.parm('rows').set(3)
        self.retime.setParms({'target1': '/Product/A', 'target2': '/Product/Nested/B', 'target3': '/Other/C'})
        layers.add(self.retime, ('/Product/A',))
        layers.add_curve(self.retime, ('/Product/Nested/B',))
        layers.add(self.retime, ('/Other/C',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        panel.resize(1000, 600)
        panel.show()
        TimelineModelTest.qt_app.processEvents()
        choice = [tr('collapse_layers')]
        class Menu(QtWidgets.QMenu):
            def exec(menu, position):
                return next(action for action in menu.actions() if action.text() == choice[0])
        def invoke(point):
            event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, point, panel.mapToGlobal(point))
            with patch.object(QtWidgets, 'QMenu', Menu):
                panel.contextMenuEvent(event)
        group = next(entry for entry in panel._layout()[0] if entry[0] == 'group' and entry[3].path == '/Product')
        hou.undos.clear()
        invoke(QtCore.QPoint(50, round(group[1].center().y())))
        visible = panel._layout()[0]
        self.assertEqual({entry[3].path for entry in visible if entry[0] == 'group'},
                         {'/Product', '/Product/Nested', '/Other'})
        self.assertEqual([entry[3].paths for entry in visible if entry[0] == 'layer'], [('/Other/C',)])
        choice[0] = tr('collapse_all')
        invoke(QtCore.QPoint(50, round(group[1].center().y())))
        self.assertNotIn('/Product/Nested', [entry[3].path for entry in panel._layout()[0] if entry[0] == 'group'])
        self.assertIn('/Other', [entry[3].path for entry in panel._layout()[0] if entry[0] == 'group'])
        invoke(QtCore.QPoint(20, 10))
        self.assertFalse([entry for entry in panel._layout()[0] if entry[0] in ('row', 'layer')])
        self.assertEqual(hou.undos.undoLabels(), ())

    def test_panel_copy_paste_menu_targets_selected_rows(self):
        from PySide6 import QtCore, QtGui, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        model.add_row(self.retime, ('/Other',))
        original = layers.add(self.retime, ('/Good',))
        original.parm('tx').set(8)
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        self.addCleanup(setattr, timeline_panel, '_clipboard', None)
        panel.resize(1000, 500)
        panel.show()
        TimelineModelTest.qt_app.processEvents()
        choice = [tr('copy')]
        test = self
        class Menu(QtWidgets.QMenu):
            def exec(menu, position):
                actions = {action.text(): action for action in menu.actions()}
                if tr('paste_layer') in actions:
                    test.assertEqual(actions[tr('paste_layer')].isEnabled(), choice[0] == tr('paste_layer'))
                    test.assertFalse(actions[tr('paste_curve')].isEnabled())
                return actions[choice[0]]
        def invoke(kind, index):
            entry = next(entry for entry in panel._layout()[0]
                         if entry[0] == kind and (entry[3].node_id if kind == 'layer' else entry[3].index) == index)
            point = entry[1].center().toPoint()
            event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, point, panel.mapToGlobal(point))
            panel.contextMenuEvent(event)
        with patch.object(QtWidgets, 'QMenu', Menu), patch.object(panel, '_selected_paths', return_value=('/Good', '/Other')):
            invoke('layer', original.sessionId())
            original.parm('tx').set(99)
            choice[0] = tr('paste_layer')
            invoke('row', 2)
        pasted = layers.nodes(self.retime)[-1]
        self.assertEqual(set(pasted.evalParm('primpattern').split()), {'/Good', '/Other'})
        self.assertEqual(pasted.evalParm('tx'), 8)

    def test_panel_layer_context_uses_item_prims_or_selected_items_and_blank_viewport(self):
        from types import SimpleNamespace
        from PySide6 import QtCore, QtGui, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        model.add_row(self.retime, ('/Other',))
        self.retime.parm('rows').set(3)
        self.retime.setParms({'target3': '/Good /Other', 'duration3': 24})
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        panel.resize(1000, 500)
        panel.show()
        app.processEvents()
        viewer = SimpleNamespace(currentSceneGraphSelection=lambda: ())
        choices = []

        test = self

        class Menu(QtWidgets.QMenu):
            def exec(menu, position):
                action = menu.actions()[0]
                test.assertEqual(action.text(), tr('new_layer'))
                test.assertTrue(action.isEnabled())
                choices.append(action.text())
                return action

        with patch.object(hou, 'isUIAvailable', return_value=True), \
                patch.object(hou, 'ui', create=True) as ui, \
                patch.object(QtWidgets, 'QMenu', Menu), \
                patch.object(QtWidgets.QMessageBox, 'warning', side_effect=lambda *args: self.fail(str(args[-1]))):
            ui.paneTabOfType.return_value = viewer
            for selected, row_index, expected in (((), 1, ('/Good',)),
                                                  (('/Other',), 1, ('/Good',)),
                                                  (('/Good',), 1, ('/Good',)),
                                                  (('/Good', '/Other'), 1, ('/Good', '/Other')),
                                                  (('/Good/geo', '/Other/geo'), 1, ('/Good', '/Other')),
                                                  (('/Good', '/Other'), None, ('/Good', '/Other'))):
                with self.subTest(selected=selected, row=row_index):
                    viewer.currentSceneGraphSelection = lambda selected=selected: selected
                    entries = panel._layout()[0]
                    if row_index is None:
                        point = QtCore.QPoint(100, int(entries[-1][1].bottom()) + 15)
                        self.assertIsNone(panel._hit(point))
                    else:
                        rect = next(rect for kind, rect, _, row in entries
                                    if kind == 'row' and row.index == row_index)
                        point = QtCore.QPoint(100, int(rect.center().y()))
                    event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard,
                                                   point, panel.mapToGlobal(point))
                    panel.contextMenuEvent(event)
                    section, = model.collect(self.retime)
                    created = section.layers[-1]
                    self.assertEqual(created.paths, expected)
                    owner = 1 if len(expected) == 1 else None
                    self.assertIn(created, model.row_layers(section)[owner])
            viewer.currentSceneGraphSelection = lambda: ('/Good', '/Other')
            viewer.setPwd = lambda node: setattr(viewer, 'currentSceneGraphSelection', lambda: ())
            panel._layer_viewer = (viewer, self.network)
            point = QtCore.QPoint(100, int(panel._layout()[0][-1][1].bottom()) + 15)
            event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard,
                                           point, panel.mapToGlobal(point))
            panel.contextMenuEvent(event)
            self.assertIsNone(panel._layer_viewer)
            self.assertEqual(model.collect(self.retime)[0].layers[-1].paths, ('/Good', '/Other'))
            self.assertEqual(len(choices), 7)
            self.assertEqual(len(layers.nodes(self.retime)), 7)

    def test_layer_selection_survives_native_path_notifications(self):
        from PySide6 import QtCore, QtWidgets, QtTest
        from motion_mixer_v2 import layers, timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        first = layers.add(self.retime, ('/Good',))
        second = layers.add(self.retime, ('/Other',))
        self.retime.setDisplayFlag(True)
        other = hou.node('/stage').createNode('subnet', 'other_timeline_context')
        self.addCleanup(other.destroy)

        class Viewer:
            def __init__(self, node):
                self.node = node
                self.current = None

            def pwd(self):
                return self.node

            def setPwd(self, node):
                self.node = node

            def currentNode(self):
                return self.current

            def currentSceneGraphSelection(self):
                return tuple(self.current.evalParm('primpattern').split()) if self.current else ()

            def setCurrentSceneGraphSelection(self, paths):
                pass

        for queued in (False, True):
            with self.subTest(queued=queued):
                panel = timeline_panel.TimelinePanel()
                self.addCleanup(panel.close)
                panel.set_context_node(self.network)
                panel.resize(1000, 400)
                panel.show()
                app.processEvents()
                viewer = Viewer(self.network)

                def select(node, viewer=None):
                    viewer.setPwd(node.parent())
                    viewer.current = node
                    for context in (node.parent(), node):
                        if queued:
                            QtCore.QTimer.singleShot(0, lambda context=context: panel.set_context_node(context))
                        else:
                            panel.set_context_node(context)

                def click(kind, index=0):
                    rect = [entry[1] for entry in panel._layout()[0] if entry[0] == kind][index]
                    QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton,
                                           pos=QtCore.QPoint(100, round(rect.center().y())))
                    app.processEvents()

                with patch.object(hou, 'isUIAvailable', return_value=True), \
                        patch.object(hou, 'ui', __import__('types').SimpleNamespace(
                            paneTabOfType=lambda *a, **k: viewer), create=True), \
                        patch.object(layers, 'select', side_effect=select):
                    for index, layer in ((0, first), (1, second), (0, first)):
                        click('layer', index)
                        self.assertEqual(panel._display.current_layer, layer.sessionId())
                        self.assertEqual(viewer.pwd(), self.retime.node('layers'))
                        self.assertEqual(viewer.currentNode(), layer)
                        self.assertEqual(panel._display.sections[0].path, self.retime.path())
                    click('row')
                    self.assertIsNone(panel._display.current_layer)
                    self.assertEqual(viewer.pwd(), self.network)
                    click('layer', 1)
                    panel.set_context_node(other)
                    self.assertIsNone(panel._display.current_layer)
                    self.assertEqual(viewer.pwd(), self.network)
                    self.assertEqual(panel._display.sections, ())
                panel.close()

    def test_node_errors_use_ui_language_and_panel_preserves_them_once(self):
        from motion_mixer_v2.strings import STRINGS
        from motion_mixer_v2.final_pose import validate_matrices
        for language in ('zh', 'en', 'ja'):
            with self.subTest(language=language), patch.dict(os.environ, MOTION_MIXER_V2_LANG=language):
                self.retime.parm('target1').set('/Missing')
                self.assertIsNone(self.retime.stage())
                errors = self.retime.errors()
                expected = ('没有匹配物体' if language == 'zh' else 'target pattern matches no prims')
                self.assertIn(expected, '\n'.join(errors))
                self.assertIn('/Missing', '\n'.join(errors))
                section, = model.collect(self.retime)
                self.assertEqual(section.errors, errors)
                self.assertIn('/Missing', section.error_paths)
                self.assertEqual(self.retime.cachedUserData('mmv2_row_error'),
                                 {'key': 'unresolved', 'paths': ('/Missing',), 'row_index': 1,
                                  'message': tr('unresolved', index=1, target='/Missing')})
                self.assertNotIn(self.retime.path(), section.error_paths)
                self.assertFalse([p for p in section.error_paths if hou.node(p) is not None],
                                 section.error_paths)
                self.retime.parm('target1').set('/Sheared')
                self.assertIsNone(self.retime.stage())
                self.assertIn('切变' if language == 'zh' else 'Sheared matrix', '\n'.join(self.retime.errors()))
                self.assertEqual(model.collect(self.retime)[0].errors, self.retime.errors())
                merge = self.network.createNode('mm_stage_merge')
                merge.setInput(0, self.source)
                merge.setInput(1, self.source)
                merge.parm('outputrangemode').set(1)
                merge.parmTuple('outputrange').deleteAllKeyframes()
                merge.parmTuple('outputrange').set((0, 3))
                self.assertIsNone(merge.stage())
                self.assertIn('切变' if language == 'zh' else 'Sheared matrix',
                              '\n'.join(merge.errors()))
                self.assertIn('/Sheared', '\n'.join(merge.errors()))
                merge.destroy()
                matrix = np.eye(4)[None]
                matrix[0, 0, 1] = .5
                with self.assertRaises(ValueError) as raised:
                    validate_matrices(matrix, '/Sheared')
                self.assertIn('切变' if language == 'zh' else 'Sheared matrix', str(raised.exception))
                self.assertIn('/Sheared', str(raised.exception))
                with self.assertRaises(ValueError) as raised:
                    model.set_ease(self.retime, 1, 30, 30)
                self.assertIn('缓入' if language == 'zh' else 'Ease in', str(raised.exception))
        self.assertTrue(all(set(values) == {'zh', 'en'} for values in STRINGS.values()))

    def test_panel_shows_node_errors_as_is_without_second_wording(self):
        self.retime.parm('target1').set('/Missing')
        self.assertIsNone(self.retime.stage())
        section, = model.collect(self.retime)
        self.assertEqual(section.errors, self.retime.errors())

    def test_inherited_shear_node_reports_path_without_partial_output(self):
        code = '''from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(stage, '/Good').AddRotateZOp()
op.Set(0., 1)
op.Set(90., 3)
UsdGeom.Xform.Define(stage, '/P').AddScaleOp().Set(Gf.Vec3f(1, 1, 1))
op = UsdGeom.Xform.Define(stage, '/P/C').AddRotateZOp()
op.Set(0., 1)
op.Set(90., 3)
'''
        self.source.parm('python').set(code)
        self.retime.parm('target1').set('/Good /P/C')
        self.retime.parm('duration1').set(2)
        self.assertIsNotNone(self.retime.stage())
        self.source.parm('python').set(code.replace('Vec3f(1, 1, 1)', 'Vec3f(2, 1, 1)'))
        before = self.source.stage().ExportToString()
        self.assertIsNone(self.retime.stage())
        self.assertIn('/P/C', '\n'.join(self.retime.errors()))
        section, = model.collect(self.retime)
        self.assertEqual(section.errors, self.retime.errors())
        self.assertIn('/P/C', section.error_paths)
        self.assertEqual(self.source.stage().ExportToString(), before)

    def test_collapse_is_hidden_no_cook_and_byte_identical_then_edit(self):
        second = self.network.createNode('mmv2_motion_retime', 'second')
        second.setInput(0, self.retime)
        before = second.stage().ExportToString()
        counts = self.retime.cookCount(), self.retime.node('retime').cookCount()
        parm = self.retime.parm('mmv2_collapsed')
        self.assertTrue(parm.parmTemplate().isHidden())
        model.set_collapsed(self.retime, True)
        self.assertTrue(model.collect(second)[0].collapsed)
        self.assertEqual(second.stage().ExportToString(), before)
        self.assertEqual((self.retime.cookCount(), self.retime.node('retime').cookCount()), counts)
        model.set_collapsed(self.retime, False)
        model.move(self.retime, 1, 49)
        self.assertFalse(model.collect(self.retime)[0].collapsed)
        self.assertEqual(self.retime.evalParm('start1'), 49)
        self.assertNotEqual(second.stage().ExportToString(), before)

    def test_panel_offscreen_drag_selection_refresh_and_cleanup(self):
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        try:
            from PySide6 import QtCore, QtWidgets, QtTest
        except ImportError:
            self.skipTest('PySide6 is unavailable')
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        panel.resize(1000, 240)
        panel.show()
        for _ in range(3):
            app.processEvents()
        entries, first, scale, _ = panel._layout()
        _, rect, section, row = next(item for item in entries if item[0] == 'row')
        bar, _, _ = panel._bar(rect, first, scale, (row.start, row.duration, row.ease_in, row.ease_out))
        point = QtCore.QPoint(round(bar.center().x()), round(bar.bottom() - 4))
        hou.undos.clear()
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
        for offset in (10, 20, 30):
            QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(offset, 0))
            app.processEvents()
            self.assertEqual(self.retime.evalParm('start1'), 1)
            self.assertEqual(len(hou.undos.undoLabels()), 0)
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton,
                                 pos=point + QtCore.QPoint(30, 0))
        app.processEvents()
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        self.assertNotEqual(self.retime.evalParm('start1'), 1)
        self.assertEqual(model.selected_paths(self.retime), ('/Good',))
        hou.undos.performUndo()
        app.processEvents()
        self.assertEqual(self.retime.evalParm('start1'), 1)
        model.selection_network(self.retime).setSelection(('/Other',))
        app.processEvents()
        self.assertEqual(model.highlighted_rows(model.collect(self.retime)[0],
                                               model.selected_paths(self.retime)), ())
        with hou.undos.disabler():
            self.retime.parm('duration1').set(1e-8)
        app.processEvents()
        entries, first, scale, _ = panel._layout()
        _, rect, _, row = next(item for item in entries if item[0] == 'row')
        bar, _, _ = panel._bar(rect, first, scale, (row.start, row.duration, row.ease_in, row.ease_out))
        point = QtCore.QPoint(round(bar.left()), round(bar.bottom() - 4))
        hou.undos.clear()
        QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(self.retime.evalParm('duration1'), 1e-8)
        self.assertEqual(len(hou.undos.undoLabels()), 0)
        registrations = tuple(panel._registrations)
        self.assertTrue(registrations)
        for _ in range(10):
            app.processEvents()
        self.assertFalse(panel._queued)
        panel.dispose()
        for node, _ in registrations:
            self.assertFalse(any(callback == panel._node_callback for _, callback in node.eventCallbacks()))
        panel.close()

    def test_grouped_display_drags_and_ease_edit_original_parameter_indices(self):
        from PySide6 import QtCore, QtWidgets, QtTest
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        targets = ('/Product/A', '/Else/B', '/Product/C')
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/A', '/Else/B', '/Product/C', '/Unscheduled'):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateXOp()
    op.Set(0., 1)
    op.Set(10., 25)
''')
        self.retime.parm('rows').set(3)
        for index, target in enumerate(targets, 1):
            self.retime.setParms({f'target{index}': target, f'duration{index}': 24})
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1200, 600)
        panel.show()
        app.processEvents()
        entries = panel._layout()[0]
        self.assertEqual([value.index for kind, _, _, value in entries if kind == 'row'], [1, 3, 2])
        self.assertEqual([row.target for row in panel._display.sections[0].rows], list(targets))
        self.assertNotIn('/Unscheduled', [value.path for kind, _, _, value in entries if kind == 'group'])
        names = ('start3', 'duration3', 'easein3', 'easeout3')
        initial = (10, 24, 3, 4)
        for part, expected in (('body', (13, 24, 3, 4)), ('left', (13, 21, 3, 4)),
                               ('right', (10, 27, 3, 4)), ('easein', (10, 24, 6, 4)),
                               ('easeout', (10, 24, 3, 1))):
            with self.subTest(part=part):
                with hou.undos.disabler():
                    self.retime.setParms(dict(zip(names, initial)))
                panel.refresh()
                entries, first, scale, _ = panel._layout()
                _, rect, _, row = next(item for item in entries if item[0] == 'row' and item[3].index == 3)
                bar, easein, easeout = panel._bar(rect, first, scale, initial)
                x = {'body': bar.center().x(), 'left': bar.left(), 'right': bar.right(),
                     'easein': easein, 'easeout': easeout}[part]
                y = bar.top() + 4 if part.startswith('ease') else bar.bottom() - 4
                point = QtCore.QPoint(round(x), round(y))
                self.assertEqual(panel._hit(point).part, part)
                hou.undos.clear()
                QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(panel._gesture.hit.row.index, 3)
                QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(round(3 * scale), 0))
                self.assertEqual(tuple(self.retime.evalParm(name) for name in names), initial)
                self.assertEqual(next(iter(dict(panel._gesture.values).values())), expected)
                QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton,
                                         pos=point + QtCore.QPoint(round(3 * scale), 0))
                app.processEvents()
                self.assertEqual(tuple(self.retime.evalParm(name) for name in names), expected)
                self.assertEqual([self.retime.evalParm(f'start{i}') for i in (1, 2)], [1, 1])
                self.assertEqual([self.retime.evalParm(f'target{i}') for i in (1, 2, 3)], list(targets))
                self.assertEqual(len(hou.undos.undoLabels()), 1)

    def test_group_tree_refreshes_from_current_targets_and_source_topology(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        code = '''from pxr import UsdGeom
stage = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(stage, '/Product/Body/A').AddTranslateXOp()
op.Set(0., 1)
op.Set(10., 25)
'''
        self.source.parm('python').set(code)
        self.retime.parm('target1').set('/Product/Body/A')
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        self.assertEqual([value.path for kind, _, _, value in panel._layout()[0] if kind == 'group'],
                         ['/Product/Body'])
        self.source.parm('python').set(code.replace('/Product/Body/A', '/Renamed/A'))
        panel.refresh()
        self.assertFalse(any(kind == 'group' for kind, _, _, _ in panel._layout()[0]))
        section = panel._display.sections[0]
        self.assertTrue(section.errors)
        self.assertEqual([(row.index, row.target, row.paths) for row in section.rows],
                         [(1, '/Product/Body/A', ())])
        self.retime.parm('target1').set('/Renamed/A')
        panel.refresh()
        self.assertEqual([value.path for kind, _, _, value in panel._layout()[0] if kind == 'group'], ['/Renamed'])
        self.assertFalse(panel._display.sections[0].errors)
        self.retime.parm('rows').set(0)
        panel.refresh()
        self.assertEqual([kind for kind, _, _, _ in panel._layout()[0]], ['header'])

    def test_panel_drags_snap_preview_and_release_to_whole_frames(self):
        from PySide6 import QtCore, QtGui, QtWidgets, QtTest
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        self.addCleanup(panel.close)
        panel.resize(1000, 240)
        panel.show()
        app.processEvents()
        names = ('start1', 'duration1', 'easein1', 'easeout1')
        cases = (
            ('body', 15.0787, (0, 24, 2, 3), (15, 24, 2, 3)),
            ('left', 15.0787, (0, 24, 2, 3), (15, 9, 1, 1)),
            ('right', 15.0787, (0, 24, 2, 3), (0, 39, 3, 5)),
            ('easein', 15.0787, (0, 24, 2, 3), (0, 24, 17, 3)),
            ('easeout', -15.0787, (0, 24, 2, 3), (0, 24, 2, 18)),
            ('left', 100.0787, (0, 24, 2, 3), (23, 1, 0, 0)),
            ('right', -100.0787, (0, 24, 0, 0), (0, 1, 0, 0)),
            ('easein', 100.0787, (0, 24, 2, 3), (0, 24, 21, 3)),
            ('easeout', -100.0787, (0, 24, 2, 3), (0, 24, 2, 22)),
            ('easein', -15.0787, (0, 24, 2, 3), (0, 24, 0, 3)),
            ('easeout', 15.0787, (0, 24, 2, 3), (0, 24, 2, 0)),
        )
        for index, (part, delta, initial, expected) in enumerate(cases):
            with self.subTest(part=part, delta=delta):
                with hou.undos.disabler():
                    self.retime.setParms(dict(zip(names, initial)))
                section, = model.collect(self.retime)
                point = QtCore.QPoint(400 + index, 80)
                offset = 100 if delta > 0 else -100
                panel.refresh()
                context = panel._gesture_context()
                row_key = panel._row_key(section, section.rows[0])
                hit = gestures.Hit('bar', section=section, row=section.rows[0], segment=0, part=part,
                                   bar=gestures.Bar((row_key, 0), *initial))
                panel._gesture = gestures.Bars('left', (point.x() - offset, point.y()), hit,
                                               gestures.replace(context, layout=gestures.replace(context.layout, scale=100 / abs(delta))),
                                               part, frozenset(((row_key, 0),)))
                hou.undos.clear()
                move = QtGui.QMouseEvent(QtCore.QEvent.Type.MouseMove, QtCore.QPointF(point),
                                        QtCore.QPointF(panel.mapToGlobal(point)),
                                        QtCore.Qt.MouseButton.NoButton,
                                        QtCore.Qt.MouseButton.LeftButton,
                                        QtCore.Qt.KeyboardModifier.NoModifier)
                app.sendEvent(panel, move)
                app.processEvents()
                self.assertEqual(panel._row_values(section, section.rows[0]), expected)
                self.assertEqual(tuple(self.retime.evalParm(name) for name in names), initial)
                self.assertEqual(len(hou.undos.undoLabels()), 0)
                QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
                app.processEvents()
                self.assertEqual(tuple(self.retime.evalParm(name) for name in names), expected)
                self.assertEqual(len(hou.undos.undoLabels()), 1)

    def test_shift_middle_scale_commits_once_and_undoes(self):
        from PySide6 import QtCore, QtWidgets, QtTest
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        names = ('start1', 'duration1', 'easein1', 'easeout1', 'stagger1')
        initial = (0, 24, 4, 6, 3)
        with hou.undos.disabler():
            self.retime.setParms(dict(zip(names, initial)))
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 240)
        panel.show()
        app.processEvents()
        _, rect, _, row = next(entry for entry in panel._layout()[0] if entry[0] == 'row')
        first, scale = panel._layout()[1:3]
        bar = panel._bar(rect, first, scale, (row.start, row.duration, row.ease_in, row.ease_out))[0]
        press = QtCore.QPoint(round(bar.left() + bar.width() * .75), round(bar.center().y()))
        end = press + QtCore.QPoint(round(scale * 12), 0)
        hou.undos.clear()
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.MiddleButton, QtCore.Qt.KeyboardModifier.ShiftModifier, press)
        QtTest.QTest.mouseMove(panel, end)
        self.assertEqual(tuple(self.retime.evalParm(name) for name in names), initial)
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.MiddleButton, QtCore.Qt.KeyboardModifier.ShiftModifier, end)
        self.assertEqual(tuple(self.retime.evalParm(name) for name in names), (0, 36, 6, 9, 3))
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        hou.undos.performUndo()
        self.assertEqual(tuple(self.retime.evalParm(name) for name in names), initial)
        hou.undos.performRedo()
        self.assertEqual(tuple(self.retime.evalParm(name) for name in names), (0, 36, 6, 9, 3))

    def test_panel_follows_nested_display_and_empty_network_changes(self):
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        try:
            from PySide6 import QtWidgets
        except ImportError:
            self.skipTest('PySide6 is unavailable')
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        self.retime.setDisplayFlag(True)
        panel = TimelinePanel()
        self.addCleanup(panel.dispose)
        panel.set_context_node(self.network)
        self.assertEqual(panel._display_root(), self.retime)
        output = self.network.createNode('null', 'nested_display')
        output.setInput(0, self.retime)
        output.setDisplayFlag(True)
        for _ in range(4):
            app.processEvents()
        self.assertEqual(panel._display_root(), output)
        self.assertNotIn(output, [node for node, _ in panel._registrations])
        empty = hou.node('/obj').createNode('lopnet', 'empty_timeline_test')
        self.addCleanup(empty.destroy)
        panel.set_context_node(empty)
        self.assertIsNone(panel._display_root())
        first = empty.createNode('mmv2_motion_retime', 'new_first')
        for _ in range(4):
            app.processEvents()
        self.assertEqual(panel._display_root(), first)
        self.assertIn(first, [node for node, _ in panel._registrations])
        panel.dispose()

    def test_deleted_retime_clears_rows_and_layers_then_undo_and_creation_refresh(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2 import layers
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        self.retime.setDisplayFlag(True)
        layers.add(self.retime, ('/Good',))
        original_path = self.retime.path()
        pinned = TimelinePanel(root=self.retime)
        following = TimelinePanel()
        following.set_context_node(self.retime)
        for panel in (pinned, following):
            self.addCleanup(panel.close)
            self.assertEqual(len(panel._display.sections[0].rows), 1)
            self.assertEqual(len(panel._display.sections[0].layers), 1)
        with hou.undos.group('Delete Retime fixture'):
            self.retime.destroy()
        for _ in range(4):
            app.processEvents()
        for panel in (pinned, following):
            self.assertEqual(panel._display.sections, ())
        hou.undos.performUndo()
        for _ in range(4):
            app.processEvents()
        for panel in (pinned, following):
            self.assertEqual(tuple(section.path for section in panel._display.sections), (original_path,))
            self.assertEqual(panel._display.sections[0].rows[0].target, '/Good')
            self.assertEqual(len(panel._display.sections[0].layers), 1)
        hou.undos.performRedo()
        for _ in range(4):
            app.processEvents()
        fresh = self.network.createNode('mmv2_motion_retime', 'new_retime')
        fresh.setInput(0, self.source)
        fresh.setDisplayFlag(True)
        fresh.parm('rows').set(1)
        fresh.parm('target1').set('/Other')
        for _ in range(4):
            app.processEvents()
        for panel in (pinned, following):
            self.assertEqual(tuple(section.path for section in panel._display.sections), (fresh.path(),))
            self.assertEqual(panel._display.sections[0].rows[0].target, '/Other')
            for node, _ in panel._registrations:
                node.type()

    def test_hand_deleted_transform_layer_disappears_and_undo_restores_it(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2 import layers
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        layer = layers.add(self.retime, ('/Good',))
        layer_path = layer.path()
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        self.assertEqual(tuple(value.path for value in panel._display.sections[0].layers), (layer_path,))
        with hou.undos.group('Delete Transform fixture'):
            layer.destroy()
        for _ in range(4):
            app.processEvents()
        self.assertEqual(panel._display.sections[0].layers, ())
        hou.undos.performUndo()
        for _ in range(4):
            app.processEvents()
        self.assertEqual(tuple(value.path for value in panel._display.sections[0].layers), (layer_path,))
        for node, _ in panel._registrations:
            node.type()

    def test_panel_ruler_tracks_playback_range_and_detaches_callback(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        old_global = hou.playbar.frameRange()
        old_playback = hou.playbar.playbackRange()
        self.addCleanup(hou.playbar.setPlaybackRange, *old_playback)
        self.addCleanup(hou.playbar.setFrameRange, *old_global)
        hou.playbar.setFrameRange(-100, 1000)
        hou.playbar.setPlaybackRange(1, 100)
        callbacks = hou.contextOptionChangeCallbacks()
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.show()
        app.processEvents()
        before_output = self.retime.stage().ExportToString()
        before_parms = self.retime.asCode()
        counts = (self.source.cookCount(), self.retime.cookCount(), self.retime.node('retime').cookCount())
        with patch.object(hou.LopNode, 'stage', side_effect=AssertionError('range change read a stage')), \
                patch.object(model, 'collect', side_effect=AssertionError('range change rebuilt rows')):
            hou.playbar.setPlaybackRange(-50, 500)
            app.processEvents()
            self.assertEqual(panel._layout()[1], -100)
            self.assertEqual((panel._display.first, panel._display.last), (-100, 1000))
        self.assertEqual((self.source.cookCount(), self.retime.cookCount(),
                          self.retime.node('retime').cookCount()), counts)
        old_frame = hou.frame()
        self.addCleanup(hou.setFrame, old_frame)
        with patch.object(model, 'collect', side_effect=AssertionError('frame change rebuilt rows')):
            for frame in range(1, 49):
                hou.setFrame(frame)
                panel._on_playbar_event(hou.playbarEvent.FrameChanged, frame)
                app.processEvents()
        self.assertEqual((self.source.cookCount(), self.retime.cookCount(),
                          self.retime.node('retime').cookCount()), counts)
        self.assertEqual(self.retime.asCode(), before_parms)
        self.assertEqual(self.retime.stage().ExportToString(), before_output)
        self.assertEqual(len(hou.contextOptionChangeCallbacks()), len(callbacks) + 1)
        panel.deactivate()
        self.assertEqual(hou.contextOptionChangeCallbacks(), callbacks)
        hou.playbar.setPlaybackRange(-80, 600)
        app.processEvents()
        self.assertEqual((panel._display.first, panel._display.last), (-100, 1000))
        panel.activate()
        self.assertEqual((panel._display.first, panel._display.last), (-100, 1000))
        self.assertEqual(len(hou.contextOptionChangeCallbacks()), len(callbacks) + 1)
        panel.dispose()
        self.assertEqual(hou.contextOptionChangeCallbacks(), callbacks)
        hou.playbar.setPlaybackRange(-90, 700)
        app.processEvents()
        self.assertEqual((panel._display.first, panel._display.last), (-100, 1000))

    def test_view_clamps_zoom_pan_and_range_changes(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with patch.object(hou.playbar, 'frameRange', return_value=(1, 101)) as frame_range:
            panel = TimelinePanel(root=self.retime)
            self.addCleanup(panel.close)
            panel.resize(1000, 300)
            panel._fit()
            self.assertEqual(panel._view, (1, 101))
            width = panel.width() - panel._label_width
            for x in (panel._label_width, panel.width() - 1):
                panel._fit()
                panel._zoom(x, 2)
                first, last = panel._view
                self.assertAlmostEqual(last - first, 50)
                self.assertGreaterEqual(first, 1)
                self.assertLessEqual(last, 101)
                panel._zoom(x, 0.01)
                self.assertEqual(panel._view, (1, 101))
            self.assertEqual(panel._clamp_view(-200, -150), (1, 51))
            self.assertEqual(panel._clamp_view(200, 250), (51, 101))
            panel._view = (70, 90)
            frame_range.return_value = (1, 80)
            panel._on_playbar_event(hou.playbarEvent.GlobalFrameRangeChanged, 1)
            self.assertEqual(panel._view, (60, 80))
            frame_range.return_value = (10, 20)
            panel._on_playbar_event(hou.playbarEvent.GlobalFrameRangeChanged, 1)
            self.assertEqual(panel._view, (10, 20))
            self.assertAlmostEqual(panel._layout()[2], width / 10)

    def test_view_uses_configure_layer_range_and_reclamps_on_edit(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        metadata = self.network.createNode('configurelayer')
        metadata.setInput(0, self.source)
        for name in ('timepersecond', 'starttime', 'endtime'):
            metadata.parm(name).deleteAllKeyframes()
        metadata.setParms({'settimepersecond': True, 'timepersecond': 48,
                           'setstarttime': True, 'starttime': 2,
                           'setendtime': True, 'endtime': 240})
        self.retime.setInput(0, metadata)
        with patch.object(hou.playbar, 'frameRange', return_value=(-100, 500)):
            panel = TimelinePanel(root=self.retime)
            self.addCleanup(panel.close)
            factor = hou.fps() / 48
            self.assertEqual((panel._display.first, panel._display.last), (2 * factor, 240 * factor))
            original_stage = hou.LopNode.stage
            with patch.object(hou.LopNode, 'stage', lambda node: None if node == self.retime else original_stage(node)):
                panel._refresh_range()
            self.assertEqual((panel._display.first, panel._display.last), (2 * factor, 240 * factor))
            panel._fit()
            panel._view = (180 * factor, 230 * factor)
            metadata.parm('endtime').set(120)
            for _ in range(8):
                app.processEvents()
            self.assertEqual((panel._display.first, panel._display.last), (2 * factor, 120 * factor))
            self.assertEqual(panel._view, (70 * factor, 120 * factor))
            metadata.parm('setstarttime').set(False)
            metadata.parm('setendtime').set(False)
            for _ in range(8):
                app.processEvents()
            self.assertEqual((panel._display.first, panel._display.last), (-100, 500))

    def test_playbar_events_refresh_only_ranges_and_unregister_on_deactivate(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        callbacks = []
        with patch.object(hou.playbar, 'addEventCallback', side_effect=callbacks.append), \
                patch.object(hou.playbar, 'removeEventCallback', side_effect=callbacks.remove), \
                patch.object(hou.playbar, 'frameRange', return_value=(-50, 500)):
            panel = TimelinePanel(root=self.retime)
            self.addCleanup(panel.close)
            panel.activate()
            self.assertEqual(callbacks, [panel._playbar_callback])
            with patch.object(panel, '_refresh_range', wraps=panel._refresh_range) as refresh, \
                    patch.object(panel, 'update') as update:
                for event in (hou.playbarEvent.PlaybackFrameRangeChanged,
                              hou.playbarEvent.GlobalFrameRangeChanged):
                    with self.subTest(event=event):
                        panel._display = type(panel._display)()
                        callbacks[0](event, 1.)
                        self.assertEqual((panel._display.first, panel._display.last), (-50, 500))
                self.assertEqual(refresh.call_count, 2)
                self.assertEqual(update.call_count, 2)
                counts = (self.source.cookCount(), self.retime.cookCount(), self.retime.node('retime').cookCount())
                with patch.object(model, 'collect', side_effect=AssertionError('frame event rebuilt rows')):
                    for frame in range(1, 11):
                        callbacks[0](hou.playbarEvent.FrameChanged, frame)
                self.assertEqual(counts, (self.source.cookCount(), self.retime.cookCount(),
                                          self.retime.node('retime').cookCount()))
                self.assertEqual(refresh.call_count, 2)
                self.assertEqual(update.call_count, 12)
                panel.deactivate()
                self.assertEqual(callbacks, [])
                panel._on_playbar_event(hou.playbarEvent.PlaybackFrameRangeChanged, 3.)
                self.assertEqual(refresh.call_count, 2)
                self.assertEqual(update.call_count, 12)
            panel.deactivate()

    def test_playbar_deactivate_only_ignores_not_available(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with patch.object(hou.playbar, 'addEventCallback'):
            for error in (hou.NotAvailable, hou.OperationFailed):
                with self.subTest(error=error.__name__):
                    panel = TimelinePanel(root=self.retime)
                    self.addCleanup(panel.close)
                    with patch.object(hou.playbar, 'removeEventCallback', side_effect=error):
                        if error is hou.NotAvailable:
                            panel.deactivate()
                        else:
                            with self.assertRaises(hou.OperationFailed):
                                panel.deactivate()

    def test_drag_survives_unrelated_events_and_release_writes_once(self):
        from PySide6 import QtCore, QtWidgets, QtTest
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 240)
        panel.show()
        app.processEvents()
        entries, first, scale, _ = panel._layout()
        _, rect, _, row = next(item for item in entries if item[0] == 'row')
        bar, _, _ = panel._bar(rect, first, scale, (row.start, row.duration, row.ease_in, row.ease_out))
        point = QtCore.QPoint(round(bar.center().x()), round(bar.bottom() - 4))
        hou.undos.clear()
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
        gesture = panel._gesture
        for event in (hou.nodeEventType.InputDataChanged, hou.nodeEventType.AppearanceChanged):
            panel._on_node_event(event, node=self.retime)
            app.processEvents()
            self.assertEqual(panel._gesture.selected, gesture.selected)
        self.source.parm('python').set(self.source.evalParm('python') + '\n')
        app.processEvents()
        self.assertEqual(panel._gesture.selected, gesture.selected)
        hou.undos.clear()
        QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(30, 0))
        app.processEvents()
        self.assertEqual(panel._gesture.selected, gesture.selected)
        expected = next(iter(dict(panel._gesture.values).values()))[0]
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton,
                                 pos=point + QtCore.QPoint(30, 0))
        app.processEvents()
        self.assertEqual(self.retime.evalParm('start1'), expected)
        self.assertEqual(len(hou.undos.undoLabels()), 1)

    def test_drag_repaints_read_no_stages_and_events_refresh_display(self):
        from PySide6 import QtCore, QtWidgets, QtTest
        from motion_mixer_v2.timeline_panel import TimelinePanel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 240)
        panel.show()
        app.processEvents()
        entries, first, scale, _ = panel._layout()
        _, rect, _, row = next(item for item in entries if item[0] == 'row')
        bar, _, _ = panel._bar(rect, first, scale, (row.start, row.duration, row.ease_in, row.ease_out))
        point = QtCore.QPoint(round(bar.center().x()), round(bar.bottom() - 4))
        hou.undos.clear()
        QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
        app.processEvents()
        counts = (self.source.cookCount(), self.retime.cookCount(), self.retime.node('retime').cookCount())
        stage_reads = []
        original_stage = hou.LopNode.stage
        def stage_read(node, *args, **kwargs):
            stage_reads.append(node.path())
            return original_stage(node, *args, **kwargs)
        with patch.object(hou.LopNode, 'stage', stage_read), \
                patch.object(model, '_paths', wraps=model._paths) as expand, \
                patch.object(model, 'collect', wraps=model.collect) as collect:
            for offset in range(1, 21):
                QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(offset, 0))
                panel.repaint()
                app.processEvents()
            self.assertEqual(stage_reads, [])
            self.assertEqual(expand.call_count, 0)
            self.assertEqual(collect.call_count, 0)
        self.assertEqual((self.source.cookCount(), self.retime.cookCount(),
                          self.retime.node('retime').cookCount()), counts)
        self.assertEqual(self.retime.evalParm('start1'), 1)
        self.assertEqual(len(hou.undos.undoLabels()), 0)
        QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton,
                                 pos=point + QtCore.QPoint(20, 0))
        app.processEvents()
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        self.retime.parm('start1').set(72)
        app.processEvents()
        self.assertEqual(next(value.start for kind, _, _, value in panel._layout()[0]
                              if kind == 'row'), 72)
        self.source.parm('python').set(self.source.evalParm('python').replace('90., 25', '90., 31'))
        app.processEvents()
        self.assertFalse(next(section.errors for kind, _, section, _ in panel._layout()[0]
                              if kind == 'header'))

    def test_deleted_drag_row_or_node_cancels_with_visible_localized_message(self):
        from PySide6 import QtCore, QtWidgets, QtTest
        from motion_mixer_v2.timeline_panel import TimelinePanel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1000, 300)
        panel.show()
        for removal in ('other-row', 'row', 'node'):
            with self.subTest(removal=removal):
                self.retime.parm('rows').set(2)
                self.retime.parm('target1').set('/Good')
                self.retime.parm('target2').set('/Other')
                self.retime.parm('duration2').set(24)
                panel.refresh()
                app.processEvents()
                entries, first, scale, _ = panel._layout()
                _, rect, _, row = [item for item in entries if item[0] == 'row'][1 if removal == 'other-row' else 0]
                bar, _, _ = panel._bar(rect, first, scale, (row.start, row.duration, row.ease_in, row.ease_out))
                point = QtCore.QPoint(round(bar.center().x()), round(bar.bottom() - 4))
                QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
                self.assertIsInstance(panel._gesture, (gestures.Pending, gestures.Bars))
                if removal != 'node':
                    model.delete_row(self.retime, 1)
                else:
                    self.retime.destroy()
                app.processEvents()
                if removal == 'other-row':
                    self.assertIsInstance(panel._gesture, (gestures.Pending, gestures.Bars))
                    self.assertEqual(next(iter(panel._gesture.selected))[0][1], '/Other')
                    QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(30, 0))
                    expected = next(iter(dict(panel._gesture.values).values()))[0]
                    QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton,
                                             pos=point + QtCore.QPoint(30, 0))
                    self.assertEqual(self.retime.evalParm('start1'), expected)
                    continue
                self.assertIsInstance(panel._gesture, gestures.Idle)
                labels = panel.findChildren(QtWidgets.QLabel)
                self.assertTrue(any(label.isVisible() and label.text() == tr('drag_cancelled')
                                    for label in labels))

    def test_drag_identity_survives_same_count_changes_or_cancels_without_writes(self):
        from PySide6 import QtCore, QtWidgets, QtTest
        from motion_mixer_v2.timeline_panel import TimelinePanel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        app = TimelineModelTest.qt_app
        panel = TimelinePanel(root=self.retime)
        self.addCleanup(panel.close)
        panel.resize(1200, 800)
        panel.show()
        cases = (
            ('delete-dragged-add', ('/Good', '/Other'), 1, None),
            ('delete-other-add', ('/Good', '/Other'), 2, 1),
            ('replace-dragged', ('/Good', '/Other'), 1, None),
            ('duplicate-shift', ('/Good', '/Good', '/Other'), 2, 3),
            ('duplicate-removed', ('/Good', '/Good', '/Other'), 2, None),
        )
        for refresh_first in (False, True):
            for change, targets, dragged, destination in cases:
                with self.subTest(change=change, refresh_first=refresh_first):
                    with hou.undos.disabler():
                        self.retime.parm('rows').set(len(targets))
                        self.retime.setParms({f'target{i}': target for i, target in enumerate(targets, 1)})
                        self.retime.setParms({f'duration{i}': 24 for i in range(1, len(targets) + 1)})
                        self.retime.setParms({f'start{i}': i * 10 for i in range(1, len(targets) + 1)})
                    panel.refresh()
                    app.processEvents()
                    entries, first, scale, _ = panel._layout()
                    _, rect, _, row = [item for item in entries if item[0] == 'row'][dragged - 1]
                    bar, _, _ = panel._bar(rect, first, scale,
                                           (row.start, row.duration, row.ease_in, row.ease_out))
                    point = QtCore.QPoint(round(bar.center().x()), round(bar.bottom() - 4))
                    QtTest.QTest.mousePress(panel, QtCore.Qt.MouseButton.LeftButton, pos=point)
                    QtTest.QTest.mouseMove(panel, point + QtCore.QPoint(30, 0))
                    expected_start = next(iter(dict(panel._gesture.values).values()))[0]
                    with hou.undos.disabler():
                        if change in ('delete-dragged-add', 'delete-other-add'):
                            self.retime.parm('rows').removeMultiParmInstance(0)
                            self.retime.parm('rows').insertMultiParmInstance(1)
                            self.retime.parm('target2').set('/Replacement')
                            self.retime.parm('duration2').set(24)
                        elif change == 'replace-dragged':
                            self.retime.parm('target1').set('/Replacement')
                        elif change == 'duplicate-shift':
                            self.retime.parm('rows').removeMultiParmInstance(2)
                            self.retime.parm('rows').insertMultiParmInstance(0)
                            self.retime.parm('target1').set('/Other')
                            self.retime.parm('duration1').set(24)
                        else:
                            self.retime.parm('rows').removeMultiParmInstance(0)
                            self.retime.parm('rows').insertMultiParmInstance(2)
                            self.retime.parm('target3').set('/Replacement')
                            self.retime.parm('duration3').set(24)
                    before = tuple(self.retime.evalParm(f'start{i}') for i in range(1, len(targets) + 1))
                    if refresh_first:
                        app.processEvents()
                    hou.undos.clear()
                    QtTest.QTest.mouseRelease(panel, QtCore.Qt.MouseButton.LeftButton,
                                             pos=point + QtCore.QPoint(30, 0))
                    app.processEvents()
                    expected = list(before)
                    if destination is not None:
                        expected[destination - 1] = expected_start
                    self.assertEqual(tuple(self.retime.evalParm(f'start{i}')
                                           for i in range(1, len(targets) + 1)), tuple(expected))
                    self.assertEqual(len(hou.undos.undoLabels()), int(destination is not None))
                    if destination is None:
                        self.assertTrue(panel._notice.isVisible())
                        self.assertEqual(panel._notice.text(), tr('drag_cancelled'))

    def test_selection_add_delete_and_fresh_parameter_reads(self):
        owner = self.retime.network()
        old_selection = owner.selection()
        self.addCleanup(owner.setSelection, old_selection)
        owner.setSelection(('/Other',))
        self.assertEqual(model.selected_paths(self.retime), ('/Other',))
        row = model.add_row(self.retime)
        self.assertEqual(row, 2)
        self.assertEqual(model.row_paths(self.retime, 2), ('/Other',))
        model.select_row(self.retime, 1)
        self.assertEqual(owner.selection(), ('/Good',))
        section, = model.collect(self.retime)
        self.assertEqual(model.highlighted_rows(section, owner.selection()), (1,))
        self.retime.parm('start1').set(72.5)
        self.assertEqual(model.collect(self.retime)[0].rows[0].start, 72.5)
        model.delete_row(self.retime, 2)
        self.assertEqual(self.retime.evalParm('rows'), 1)

    def test_row_selection_only_topmost_animated_targets_and_descendant_highlights(self):
        self.source.parm('python').set('''from pxr import Gf, UsdGeom, UsdShade
stage = hou.pwd().editableStage()
UsdGeom.Xform.Define(stage, '/Product').AddTranslateOp().Set(Gf.Vec3d(1, 0, 0))
UsdGeom.Scope.Define(stage, '/Product/Scope')
UsdShade.Material.Define(stage, '/Product/Material')
UsdGeom.Xform.Define(stage, '/Product/Static').AddRotateZOp().Set(30.)
for path in ('/Product/A', '/Product/A/Child', '/Product/B'):
    op = UsdGeom.Xform.Define(stage, path).AddRotateZOp()
    op.Set(0., 1)
    op.Set(90., 25)
UsdGeom.Mesh.Define(stage, '/Product/A/Mesh')
''')
        self.retime.parm('target1').set('/Product/**')
        expected = ('/Product/A', '/Product/B')
        self.assertEqual(model.row_paths(self.retime, 1), expected)
        model.select_row(self.retime, 1)
        self.assertEqual(model.selected_paths(self.retime), expected)
        section, = model.collect(self.retime)
        self.assertEqual(section.rows[0].paths, expected)
        for path in ('/Product/A', '/Product/A/Child', '/Product/A/Mesh', '/Product/B'):
            with self.subTest(path=path):
                self.assertEqual(model.highlighted_rows(section, (path,)), (1,))
        for path in ('/Product', '/Product/Static', '/Product/AB', '/Product/Material'):
            with self.subTest(path=path):
                self.assertEqual(model.highlighted_rows(section, (path,)), ())

    def test_highlight_uses_exact_row_or_nearest_ancestor(self):
        from dataclasses import replace
        section, = model.collect(self.retime)
        row = section.rows[0]
        section = replace(section, rows=tuple(
            replace(row, index=index, target=path, paths=(path,))
            for index, path in enumerate(('/Product', '/Product/A', '/Product/A/Child'), 1)))
        self.assertEqual(model.highlighted_rows(section, ('/Product/A/Child',)), (3,))
        self.assertEqual(model.highlighted_rows(section, ('/Product/A/Child/Mesh',)), (3,))
        self.assertEqual(model.highlighted_rows(section, ('/Product', '/Product/A/Child')), (1, 3))
        self.assertEqual(model.highlighted_rows(section, ('/Product/AB',)), (1,))

    def test_child_context_new_layer_excludes_parent(self):
        from types import SimpleNamespace
        from PySide6 import QtCore, QtGui, QtWidgets
        from motion_mixer_v2 import timeline_panel
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.source.parm('python').set("""from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product', '/Product/Child', '/Product/Child/Mesh'):
    UsdGeom.Xform.Define(stage, path)
""")
        self.retime.parm('rows').set(2)
        self.retime.setParms({'target1': '/Product', 'target2': '/Product/Child', 'duration2': 24})
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        panel.resize(1000, 500)
        panel.show()
        TimelineModelTest.qt_app.processEvents()
        rect = next(rect for kind, rect, _, row in panel._layout()[0]
                    if kind == 'row' and row.index == 2)
        point = QtCore.QPoint(100, int(rect.center().y()))
        event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard,
                                       point, panel.mapToGlobal(point))
        class Menu(QtWidgets.QMenu):
            def exec(menu, position):
                return menu.actions()[0]
        viewer = SimpleNamespace(currentSceneGraphSelection=lambda: ('/Product/Child', '/Product/Child/Mesh'))
        with patch.object(hou, 'isUIAvailable', return_value=True), \
                patch.object(hou, 'ui', create=True) as ui, \
                patch.object(QtWidgets, 'QMenu', Menu):
            ui.paneTabOfType.return_value = viewer
            panel.contextMenuEvent(event)
        section, = model.collect(self.retime)
        self.assertEqual(section.layers[-1].paths, ('/Product/Child',))

    def test_static_only_row_selects_topmost_matches_in_scene_order(self):
        self.source.parm('python').set('''from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
UsdGeom.Xform.Define(stage, '/Product')
UsdGeom.Xform.Define(stage, '/Product/Z').AddTranslateOp().Set(Gf.Vec3d(1, 0, 0))
UsdGeom.Mesh.Define(stage, '/Product/Z/Mesh')
UsdGeom.Scope.Define(stage, '/Product/A')
UsdGeom.Mesh.Define(stage, '/Product/A/Mesh')
''')
        self.retime.parm('target1').set('/Product/A /Product/A/** /Product/Z /Product/Z/**')
        expected = ('/Product/Z', '/Product/A')
        self.assertEqual(model.row_paths(self.retime, 1), expected)
        model.select_row(self.retime, 1)
        self.assertEqual(set(model.selected_paths(self.retime)), set(expected))
        section, = model.collect(self.retime)
        self.assertEqual(section.rows[0].paths, expected)
        for path in (*expected, '/Product/Z/Mesh', '/Product/A/Mesh'):
            with self.subTest(path=path):
                self.assertEqual(model.highlighted_rows(section, (path,)), (1,))
        self.assertEqual(model.highlighted_rows(section, ('/Product', '/Product/AB')), ())
        self.retime.parm('target1').set('/Product/Z/Mesh')
        self.assertEqual(model.row_paths(self.retime, 1), ('/Product/Z/Mesh',))
        self.retime.parm('target1').set('/Missing')
        self.assertEqual(model.row_paths(self.retime, 1), ())

    def test_edits_group_atomic_changes_and_reject_invalid_timing(self):
        hou.undos.clear()
        model.set_ease(self.retime, 1, 5., 5.)
        model.set_duration(self.retime, 1, 30., start=-5.)
        self.assertEqual(len(hou.undos.undoLabels()), 2)
        hou.undos.performUndo()
        self.assertEqual(self.retime.evalParm('duration1'), 24)
        self.assertEqual(self.retime.evalParm('start1'), 1)
        for edit in (lambda: model.set_duration(self.retime, 1, 9.),
                     lambda: model.set_ease(self.retime, 1, 20., 20.),
                     lambda: model.move(self.retime, 1, float('nan'))):
            with self.assertRaises(ValueError):
                edit()
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        model.reset_ease(self.retime, 1)
        self.assertEqual((self.retime.evalParm('easein1'), self.retime.evalParm('easeout1')), (0, 0))
        hou.undos.performUndo()
        self.assertEqual((self.retime.evalParm('easein1'), self.retime.evalParm('easeout1')), (5, 5))

    def test_ten_edits_undo_exact_redo_save_and_reopen_new_process(self):
        require_assets(self, 'scene_explore/assembly.usdc')
        global EVIDENCE
        scratch = tempfile.TemporaryDirectory(prefix='mmv2-timeline-')
        self.addCleanup(scratch.cleanup)
        EVIDENCE = Path(scratch.name)
        assembly = asset_path('scene_explore/assembly.usdc')
        self.source.parm('python').set(f'from pxr import Sdf\nhou.pwd().editableLayer().subLayerPaths = [{str(assembly)!r}]\n')
        original = Usd.Stage.Open(str(assembly))
        paths = tuple(str(p.GetPath()) for p in original.Traverse() if UsdGeom.Xformable(p))
        self.assertEqual(len(paths), 44)
        self.retime.parm('rows').set(2)
        self.retime.parm('target1').set(' '.join(paths[:-1]))
        self.retime.parm('target2').set(paths[-1])
        self.retime.parm('duration2').set(24)
        before_structure, before = xform_values(self.retime.stage(), paths)
        _, input_values = xform_values(original, paths)
        np.testing.assert_array_equal(before, input_values)
        hou.hipFile.save(str(EVIDENCE / 'timeline-before.hiplc'))
        hou.undos.clear()
        edits = (
            lambda: model.move(self.retime, 1, 53),
            lambda: model.set_duration(self.retime, 1, 30),
            lambda: model.set_ease(self.retime, 1, 5, 5),
            lambda: model.toggle_reverse(self.retime, 1),
            lambda: model.move(self.retime, 2, 60),
            lambda: model.set_duration(self.retime, 2, 32),
            lambda: model.set_ease(self.retime, 2, 4, 6),
            lambda: model.delete_row(self.retime, 2),
            lambda: model.add_row(self.retime, (paths[-1],)),
            lambda: model.toggle_reverse(self.retime, 2),
        )
        for index, edit in enumerate(edits, 1):
            edit()
            self.assertEqual(len(hou.undos.undoLabels()), index)
            self.assertIsNotNone(self.retime.stage())
            self.assertFalse(self.retime.errors())
        edited_structure, edited = xform_values(self.retime.stage(), paths)
        self.assertFalse(np.array_equal(edited, before))
        for _ in edits:
            hou.undos.performUndo()
        structure, values = xform_values(self.retime.stage(), paths)
        self.assertEqual(structure, before_structure)
        np.testing.assert_array_equal(values, before)
        self.assertEqual(len(hou.undos.redoLabels()), 10)
        for _ in edits:
            hou.undos.performRedo()
        structure, values = xform_values(self.retime.stage(), paths)
        self.assertEqual(structure, edited_structure)
        np.testing.assert_array_equal(values, edited)
        hip = EVIDENCE / 'timeline-edited.hiplc'
        hou.hipFile.save(str(hip))
        np.savez(EVIDENCE / 'timeline-expected.npz', values=edited)
        request = {'hip': str(hip), 'node': self.retime.path(), 'paths': paths,
                   'structure': edited_structure}
        (EVIDENCE / 'reopen-request.json').write_text(json.dumps(request))
        run = subprocess.run([str(Path(hou.getenv('HFS')) / 'bin/hython'),
                              str(Path(__file__).resolve()), '--reopen'],
                             capture_output=True, text=True, env=dict(os.environ, MMV2_TIMELINE_SCRATCH=str(EVIDENCE)))
        (EVIDENCE / 'reopen.log').write_text(run.stdout + run.stderr)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        result = json.loads((EVIDENCE / 'reopen-result.json').read_text())
        self.assertEqual(result['max_error'], 0)
        evidence = {'prims': len(paths), 'frames': 337, 'scalar_values': len(before),
                    'edits': 10, 'input_error': 0, 'undo_error': 0, 'redo_error': 0,
                    'reopen_process_exit': run.returncode, 'reopen_error': result['max_error']}
        (EVIDENCE / 'timeline-acceptance.json').write_text(json.dumps(evidence, indent=2) + '\n')

    def test_batch_reverse_reset_ease_and_expand_all_toggle(self):
        from PySide6 import QtCore, QtGui, QtWidgets
        from motion_mixer_v2 import layers, timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.source.parm('python').set("""from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/A', '/Product/B'):
    UsdGeom.Xform.Define(stage, path).AddTranslateXOp().Set(1, 1)
""")
        self.retime.parm('rows').set(2)
        self.retime.setParms({'target1': '/Product/A', 'duration1': 24, 'easein1': 4, 'easeout1': 4,
                              'target2': '/Product/B', 'duration2': 24, 'easein2': 6, 'easeout2': 2})
        layers.add(self.retime, ('/Product/A',))
        panel = timeline_panel.TimelinePanel(root=self.retime)
        self.addCleanup(panel.dispose)
        panel.resize(1000, 500)
        panel.show()
        TimelineModelTest.qt_app.processEvents()
        # Select both bars and invoke batch reverse + reset ease (one undo each).
        section = panel._display.sections[0]
        panel._selected_bars = {panel._bar_key(section, r, 0) for r in section.rows}
        panel._sync_selection()
        row_entry = next(entry for entry in panel._layout()[0] if entry[0] == 'row')
        point = QtCore.QPoint(int(panel._label_width + 50), int(row_entry[1].center().y()))
        choice = [tr('reverse')]
        class Menu(QtWidgets.QMenu):
            def exec(menu, position):
                return next(action for action in menu.actions() if not action.isSeparator() and action.text() == choice[0])
        hou.undos.clear()
        with patch.object(QtWidgets, 'QMenu', Menu):
            panel.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, point, panel.mapToGlobal(point)))
        self.assertEqual((self.retime.evalParm('reverse1'), self.retime.evalParm('reverse2')), (1, 1))
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        choice[0] = tr('reset_ease')
        with patch.object(QtWidgets, 'QMenu', Menu):
            panel.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, point, panel.mapToGlobal(point)))
        self.assertEqual((self.retime.evalParm('easein1'), self.retime.evalParm('easeout1'),
                          self.retime.evalParm('easein2'), self.retime.evalParm('easeout2')), (0, 0, 0, 0))
        self.assertEqual(len(hou.undos.undoLabels()), 2)
        # Collapse all then verify same menu slot flips to Expand all and unfolds everything.
        group = next(entry for entry in panel._layout()[0] if entry[0] == 'group' and entry[3].path == '/Product')
        g_point = group[1].center().toPoint()
        choice[0] = tr('collapse_all')
        with patch.object(QtWidgets, 'QMenu', Menu):
            panel.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, g_point, panel.mapToGlobal(g_point)))
        self.assertFalse([entry for entry in panel._layout()[0] if entry[0] in ('row', 'layer')])
        seen_labels = []
        class CheckMenu(QtWidgets.QMenu):
            def exec(menu, position):
                seen_labels[:] = [a.text() for a in menu.actions()]
                return next(a for a in menu.actions() if a.text() == tr('expand_all'))
        with patch.object(QtWidgets, 'QMenu', CheckMenu):
            panel.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, g_point, panel.mapToGlobal(g_point)))
        self.assertEqual(seen_labels, [tr('select_children'), tr('expand_all'), tr('collapse_layers')])
        self.assertTrue([entry for entry in panel._layout()[0] if entry[0] == 'layer'])

    def test_nla_inspector_sequence_stagger_hotkeys_filter_and_timing_clipboard(self):
        from PySide6 import QtCore, QtGui, QtWidgets
        from motion_mixer_v2 import timeline_chrome, timeline_panel
        from motion_mixer_v2.strings import tr
        TimelineModelTest.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.source.parm('python').set("""from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/PanelA', '/Product/ScrewB'):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateOp()
    op.Set(Gf.Vec3d(0, 0, 0), 1)
    op.Set(Gf.Vec3d(5, 0, 0), 25)
""")
        self.retime.parm('rows').set(2)
        self.retime.setParms({'target1': '/Product/PanelA', 'start1': 10, 'duration1': 20, 'easein1': 4, 'easeout1': 4,
                              'target2': '/Product/ScrewB', 'start2': 15, 'duration2': 12, 'easein2': 0, 'easeout2': 0})
        container = timeline_chrome.TimelineContainer(root=self.retime)
        panel = container.panel
        self.addCleanup(panel.dispose)
        self.addCleanup(container.close)
        self.addCleanup(setattr, timeline_panel, '_timing_clipboard', None)
        container.resize(1100, 520)
        container.show()
        TimelineModelTest.qt_app.processEvents()
        # Filter narrows visible rows without altering node parms.
        container.filter_edit.setText('Screw')
        self.assertEqual([entry[3].index for entry in panel._layout()[0] if entry[0] == 'row'], [2])
        container.filter_edit.setText('')
        # Select both bars: inspector shows mixed marker for duration and applies batch pre_hold in one undo.
        section = panel._display.sections[0]
        panel._selected_bars = {panel._bar_key(section, r, 0) for r in section.rows}
        panel._sync_selection()
        self.assertEqual(container._num_fields['duration'].text(), '—')
        hou.undos.clear()
        panel.apply_row_properties(pre_hold=False)
        self.assertEqual((self.retime.evalParm('prehold1'), self.retime.evalParm('prehold2')), (0, 0))
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        # Sequence stagger chains ScrewB after PanelA end (10 + 20 + 2 = 32).
        panel.stagger_selection(2, chain=True)
        self.assertEqual((self.retime.evalParm('start1'), self.retime.evalParm('start2')), (10.0, 32.0))
        # '[' aligns selected starts to playhead frame.
        hou.setFrame(50)
        panel.align_selected('start')
        self.assertEqual((self.retime.evalParm('start1'), self.retime.evalParm('start2')), (50.0, 50.0))
        # Copy timing from row 1 and paste to row 2.
        row1_entry = next(e for e in panel._layout()[0] if e[0] == 'row' and e[3].index == 1)
        row2_entry = next(e for e in panel._layout()[0] if e[0] == 'row' and e[3].index == 2)
        panel._selected_bars = {panel._bar_key(section, section.rows[0], 0)}
        panel._sync_selection()
        choice = [tr('copy_timing')]
        class Menu(QtWidgets.QMenu):
            def exec(menu, position):
                return next(a for a in menu.actions() if not a.isSeparator() and a.text() == choice[0])
        with patch.object(QtWidgets, 'QMenu', Menu):
            p1 = QtCore.QPoint(int(panel._label_width + 50), int(row1_entry[1].center().y()))
            panel.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, p1, panel.mapToGlobal(p1)))
            choice[0] = tr('paste_timing')
            p2 = QtCore.QPoint(int(panel._label_width + 50), int(row2_entry[1].center().y()))
            panel.contextMenuEvent(QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Reason.Keyboard, p2, panel.mapToGlobal(p2)))
        self.assertEqual((self.retime.evalParm('duration2'), self.retime.evalParm('easein2')), (20.0, 4.0))


def reopen():
    request = json.loads((EVIDENCE / 'reopen-request.json').read_text())
    hou.hipFile.load(request['hip'], suppress_save_prompt=True, ignore_load_warnings=True)
    node = hou.node(request['node'])
    stage = node.stage()
    assert stage is not None and not node.errors(), node.errors()
    structure, values = xform_values(stage, request['paths'])
    assert json.loads(json.dumps(structure)) == request['structure']
    with np.load(EVIDENCE / 'timeline-expected.npz') as expected:
        np.testing.assert_array_equal(values, expected['values'])
        error = float(np.max(np.abs(values - expected['values'])))
    (EVIDENCE / 'reopen-result.json').write_text(json.dumps({'max_error': error, 'pid': os.getpid()}))
    print('Reopened in new hython process, xform sample error', error)


if __name__ == '__main__':
    import sys
    if '--reopen' in sys.argv:
        reopen()
    else:
        unittest.main()
