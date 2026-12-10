"""End-to-end verification for v2.0.2 blind-user audit fixes and 1-100 default range."""
import os
import unittest

import hou
from pxr import Gf, Sdf, Usd, UsdGeom

from motion_mixer_v2 import layers, output_range, rows as row_codec, timeline_model as model
from motion_mixer_v2.strings import tr


def _set_sample_behavior(node, value):
    for name in ('sample_behavior', 'samplebehavior'):
        parm = node.parm(name)
        if parm is not None:
            parm.set(value)
            return
    raise AssertionError(f'No sample behavior parameter on {node.path()}')


class V202AuditFixesTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'v202_audit_test')
        self.source = self.network.createNode('pythonscript', 'source')
        self.source.parm('python').set('''from pxr import Gf, Sdf, Usd, UsdGeom
stage = hou.pwd().editableStage()
cab = UsdGeom.Xform.Define(stage, '/Cabinet').GetPrim()
col = Usd.CollectionAPI.Apply(cab, 'dowels')
for idx, name in enumerate(('Dowel1', 'Dowel2')):
    xf = UsdGeom.Xform.Define(stage, f'/Cabinet/{name}')
    op = xf.AddTranslateYOp()
    op.Set(0., 1)
    op.Set(5., 17)
    col.CreateIncludesRel().AddTarget(xf.GetPath())
for idx, name in enumerate(('Screw1', 'Screw2')):
    xf = UsdGeom.Xform.Define(stage, f'/Cabinet/{name}')
    op = xf.AddRotateZOp()
    op.Set(0., 1)
    op.Set(360., 21)
    xf.GetPrim().CreateAttribute('hw:role', Sdf.ValueTypeNames.String).Set('screw')
pivoted = UsdGeom.Xform.Define(stage, '/Cabinet/Door')
pivoted.AddTranslateOp(UsdGeom.XformOp.PrecisionDouble, 'pivot').Set(Gf.Vec3d(1.5, 2.5, -0.5))
op = pivoted.AddRotateYOp()
op.Set(0., 1)
op.Set(90., 25)
''')

    def tearDown(self):
        with hou.undos.disabler():
            self.network.destroy()

    def test_root_slash_target_does_not_hang_and_errors_cleanly(self):
        node = self.network.createNode('mmv2_motion_retime', 'layer')
        node.setInput(0, self.source)
        node.parm('rows').set(1)
        node.parm('target1').set('/')
        node.parm('duration1').set(10)
        node.stage()
        self.assertTrue(node.errors(), 'Expected unresolved target error for "/"')

    def test_unauthored_and_single_frame_stage_default_to_1_100_and_manual_adjusts(self):
        from PySide6 import QtWidgets
        from motion_mixer_v2.timeline_chrome import TimelineContainer
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

        # Case 1: unauthored stage range
        node = self.network.createNode('mmv2_motion_retime', 'layer')
        node.setInput(0, self.source)
        self.assertEqual(output_range.effective_range(node), (1, 100))

        container = TimelineContainer(root=node)
        self.addCleanup(container.panel.dispose)
        self.addCleanup(container.close)
        app.processEvents()
        self.assertEqual((container.panel._display.first, container.panel._display.last), (1.0, 100.0))
        self.assertEqual(container.range_btn.text(), tr('range_default_badge', first=1, last=100))

        # Case 2: degenerate 1-frame authored stage (start == end == 1.0, common in static USD exports)
        cfg = self.network.createNode('configurelayer', 'one_frame')
        cfg.setInput(0, self.source)
        for name in ('timepersecond', 'starttime', 'endtime'):
            cfg.parm(name).deleteAllKeyframes()
        cfg.setParms({'settimepersecond': True, 'timepersecond': hou.fps(),
                      'setstarttime': True, 'starttime': 1, 'setendtime': True, 'endtime': 1})
        node.setInput(0, cfg)
        self.assertFalse(output_range.has_valid_stage_range(cfg.stage()))
        self.assertEqual(output_range.effective_range(node), (1, 100))
        container.panel.refresh()
        app.processEvents()
        self.assertEqual((container.panel._display.first, container.panel._display.last), (1.0, 100.0))
        self.assertEqual(container.range_btn.text(), tr('range_default_badge', first=1, last=100))

        # mm_stage also falls back to (1, 100) on 1-frame stage
        stage_merge = self.network.createNode('mm_stage_merge', 'stage')
        stage_merge.setInput(0, node)
        self.assertEqual(output_range.effective_range(stage_merge, cfg.stage()), (1, 100))

        # Adjusting to Manual updates both output range and timeline panel ruler
        model.set_output_range(node, 'manual', 1, 180)
        container.panel.refresh()
        app.processEvents()
        self.assertEqual(output_range.effective_range(node), (1, 180))
        self.assertEqual((container.panel._display.first, container.panel._display.last), (1.0, 180.0))
        self.assertEqual(container.range_btn.text(), tr('range_manual_badge', first=1, last=180))

        # Valid multi-frame stage range works when switching back to input mode
        cfg.parm('endtime').set(60)
        model.set_output_range(node, 'input')
        container.panel.refresh()
        app.processEvents()
        self.assertEqual(output_range.effective_range(node), (1, 60))
        self.assertEqual((container.panel._display.first, container.panel._display.last), (1.0, 60.0))
        self.assertEqual(container.range_btn.text(), tr('range_input_badge', first=1, last=60))

    def test_single_sample_warnings_on_layer_and_stage_merge(self):
        cube = self.network.createNode('cube', 'cube')
        cube.parm('primpath').set('/Box')
        xform = self.network.createNode('xform', 'anim_xform')
        xform.setInput(0, cube)
        xform.parm('primpattern').set('/Box')
        for frame, val in ((1, 0.0), (20, 5.0)):
            key = hou.Keyframe()
            key.setFrame(frame)
            key.setValue(val)
            xform.parm('tx').setKeyframe(key)
        _set_sample_behavior(xform, 'single')

        cube2 = self.network.createNode('cube', 'cube2')
        cube2.parm('primpath').set('/OtherBox')
        # mm_stage warns when fed by single-sample Transform LOP
        merge = self.network.createNode('mm_stage_merge', 'stage')
        merge.setInput(0, xform)
        merge.setInput(1, cube2)
        merge.cook(force=True)
        merge_warnings = '\n'.join(merge.warnings())
        self.assertIn(xform.path(), merge_warnings)

        # mm_layer warns when single-sample op is present
        layer = self.network.createNode('mmv2_motion_retime', 'layer')
        layer.setInput(0, xform)
        layer.parm('rows').set(1)
        layer.parm('target1').set('/Box')
        layer.parm('duration1').set(20)
        layer.cook(force=True)
        layer_warnings = '\n'.join(layer.warnings())
        self.assertIn(xform.path(), layer_warnings)

        # Switching upstream Transform LOP to multi clears both warnings
        _set_sample_behavior(xform, 'multi')
        merge.cook(force=True)
        layer.cook(force=True)
        self.assertEqual(merge.warnings(), ())
        self.assertEqual(layer.warnings(), ())

    def test_partial_missing_and_overlapping_rows_emit_warnings(self):
        node = self.network.createNode('mmv2_motion_retime', 'layer')
        node.setInput(0, self.source)
        node.parm('rows').set(2)
        node.setParms({
            'target1': '/Cabinet/Dowel1 /Cabinet/DoesNotExist', 'duration1': 16,
            'target2': '/Cabinet/Dowel1', 'duration2': 16,
        })
        node.cook(force=True)
        warnings = '\n'.join(node.warnings())
        self.assertIn('/Cabinet/DoesNotExist', warnings)
        self.assertIn('Dowel1', warnings)

    def test_manual_plus_row_target_changed_auto_computes_duration(self):
        node = self.network.createNode('mmv2_motion_retime', 'layer')
        node.setInput(0, self.source)
        node.parm('rows').set(2)
        model.rows_changed({'node': node, 'parm': node.parm('rows')}, selection_provider=lambda _node: ())
        node.parm('target1').set('/Cabinet.collection:dowels')
        model.target_changed({'node': node, 'parm': node.parm('target1')})
        node.parm('target2').set('%attribequals(hw:role, screw)')
        model.target_changed({'node': node, 'parm': node.parm('target2')})
        factor = hou.fps() / self.source.stage().GetTimeCodesPerSecond()
        self.assertAlmostEqual(node.evalParm('duration1'), 16.0 * factor, places=5)
        self.assertAlmostEqual(node.evalParm('duration2'), 20.0 * factor, places=5)

    def test_segment_cut_and_time_curve_keep_internal_parms_hidden(self):
        node = self.network.createNode('mmv2_motion_retime', 'layer')
        node.setInput(0, self.source)
        model.add_row(node, ('/Cabinet/Door',))
        model.cut_segment(node, 1, 0, 12)
        layers.add_curve(node, ('/Cabinet/Door',))
        visible = [p.name() for p in node.parms() if not p.parmTemplate().isHidden()]
        self.assertEqual(visible, ['rows', 'target1'])

    def test_pattern_offset_layer_preserves_pattern_and_single_prim_inherits_pivot(self):
        node = self.network.createNode('mmv2_motion_retime', 'layer')
        node.setInput(0, self.source)
        node.parm('rows').set(2)
        node.parm('target1').set('/Cabinet.collection:dowels')
        node.parm('target2').set('/Cabinet/Door')

        pat_layer = layers.add(node, ('/Cabinet/Dowel1', '/Cabinet/Dowel2'),
                               pattern='/Cabinet.collection:dowels')
        self.assertEqual(pat_layer.evalParm('primpattern'), '/Cabinet.collection:dowels')
        self.assertEqual(pat_layer.evalParm('usexformcommonapi'), 0)
        section, = model.collect(node, upstream=False)
        grouped = model.row_layers(section)
        self.assertEqual([l.node_id for l in grouped[1]], [pat_layer.sessionId()])

        door_layer = layers.add(node, ('/Cabinet/Door',))
        self.assertEqual(door_layer.evalParm('usexformcommonapi'), 0)
        self.assertEqual(tuple(round(v, 4) for v in door_layer.evalParmTuple('p')), (1.5, 2.5, -0.5))

    def test_hda_help_and_standalone_zh_localization(self):
        for type_name in ('mmv2_motion_retime', 'mm_stage_merge'):
            node_type = hou.nodeType(hou.lopNodeTypeCategory(), type_name)
            self.assertIsNotNone(node_type)
            help_text = node_type.definition().sections()['Help'].contents()
            self.assertTrue(help_text.strip(), f'Missing Help section on {type_name}')
        if os.environ.get('MOTION_MIXER_V2_LANG') == 'zh' or os.environ.get('LC_ALL', '').startswith('zh'):
            node = self.network.createNode('mmv2_motion_retime', 'zh_only_layer')
            self.assertEqual(node.parm('rows').description(), '行')


if __name__ == '__main__':
    unittest.main()
