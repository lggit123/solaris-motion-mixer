import unittest
import hou
from motion_mixer_v2.retime import action_range



def _scene_text(stage):
    """Export scene content, ignoring Houdini's per-node layer bookkeeping."""
    layer = stage.Flatten()
    for prim in layer.rootPrims:
        if prim.name == 'HoudiniLayerInfo':
            del layer.rootPrims[prim.name]
    layer.customLayerData = {}
    return layer.ExportToString()

class HoudiniReviewTest(unittest.TestCase):
    def setUp(self):
        self.fps = hou.fps()
        hou.setFps(24)
        self.network = hou.node('/stage').createNode('subnet', 'brief3_test')

    def tearDown(self):
        self.network.destroy()
        hou.setFps(self.fps)

    def test_new_retime_is_zero_row_passthrough_and_panel_adds_explicit_selection(self):
        from motion_mixer_v2 import timeline_model as model
        source = self.network.createNode('pythonscript')
        source.parm('python').set('''from pxr import UsdGeom
op = UsdGeom.Xform.Define(hou.pwd().editableStage(), '/Part').AddTranslateXOp()
op.Set(0., 1)
op.Set(24., 25)
''')
        node = self.network.createNode('mmv2_motion_retime')
        node.setInput(0, source)
        self.assertEqual(node.evalParm('rows'), 0)
        self.assertIsNone(node.parm('target1'))
        stage = node.stage()
        self.assertIsNotNone(stage, node.errors())
        self.assertFalse(node.errors())
        self.assertEqual(_scene_text(stage), _scene_text(source.stage()))
        owner = model.selection_network(node)
        selection = owner.selection()
        self.addCleanup(owner.setSelection, selection)
        owner.setSelection(('/Part',))
        self.assertEqual(model.add_row(node), 1)
        self.assertEqual(node.evalParm('target1'), '/Part')
        self.assertFalse(node.errors())

    def test_overlap_adapter_marks_explicit_paths_per_prim_and_later_ties(self):
        from motion_mixer_v2.lop import rows_from_node
        source = self.network.createNode('pythonscript')
        source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/A', '/Product/B'):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateXOp()
    op.Set(0., 1)
    op.Set(24., 25)
''')
        node = self.network.createNode('mmv2_motion_retime')
        node.setInput(0, source)
        node.parm('rows').set(2)
        node.parm('outputrangemode').set(1)
        node.parmTuple('outputrange').deleteAllKeyframes()
        node.parmTuple('outputrange').set((1, 25))
        node.setParms({'target1': '/Product/A /Product/**', 'target2': '/Product/**',
                       'reverse1': True, 'duration1': 24, 'duration2': 24})
        rows = rows_from_node(node, source.stage())
        self.assertEqual(rows[0].explicit_paths, frozenset(('/Product/A',)))
        self.assertEqual(rows[1].explicit_paths, frozenset())
        stage = node.stage()
        self.assertIsNotNone(stage, node.errors())
        self.assertFalse(node.errors())
        self.assertEqual(stage.GetAttributeAtPath('/Product/A.xformOp:translateX').Get(1), 24.)
        self.assertEqual(stage.GetAttributeAtPath('/Product/B.xformOp:translateX').Get(1), 0.)

    def test_static_ops_merge_default_and_chained_action_range(self):
        source = self.network.createNode('pythonscript')
        source.parm('python').set('''from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
UsdGeom.Xform.Define(stage, '/Product/Static').AddTranslateOp().Set(Gf.Vec3d(7, 0, 0))
UsdGeom.Xform.Define(stage, '/Product/Single').AddRotateZOp().Set(30., 1)
op = UsdGeom.Xform.Define(stage, '/Product/Animated').AddRotateZOp()
op.Set(0., 1)
op.Set(1080., 25)
''')
        first = self.network.createNode('mmv2_motion_retime')
        first.setInput(0, source)
        first.parm('outputrangemode').set(1)
        first.parmTuple('outputrange').deleteAllKeyframes()
        first.parmTuple('outputrange').set((0, 80))
        first.parm('rows').set(1)
        first.parm('target1').set('/Product/**')
        first.parm('start1').set(49)
        first.parm('duration1').set(24)
        stage = first.stage()
        self.assertFalse(first.errors(), first.errors())
        self.assertEqual(stage.GetAttributeAtPath('/Product/Static.xformOp:translate').GetTimeSamples(), [])
        self.assertEqual(stage.GetAttributeAtPath('/Product/Single.xformOp:rotateZ').GetTimeSamples(), [1.])
        self.assertEqual(stage.GetAttributeAtPath('/Product/Animated.xformOp:rotateZ').GetTimeSamples(), list(range(49, 74)))
        merge = self.network.createNode('mm_stage_merge')
        merge.setInput(0, source)
        merge.setInput(1, first)
        merge.parm('outputrangemode').set(1)
        merge.parmTuple('outputrange').deleteAllKeyframes()
        merge.parmTuple('outputrange').set((0, 80))
        merged = merge.stage()
        self.assertFalse(merge.errors(), merge.errors())
        for path in ('/Product/Static', '/Product/Single'):
            self.assertFalse(merged.GetPrimAtPath(path).HasAttribute('xformOp:translate:mmv2FinalPose'), path)
        self.assertTrue(merged.GetPrimAtPath('/Product/Animated').HasAttribute('xformOp:translate:mmv2FinalPose'))
        stage = first.stage()
        self.assertEqual(action_range(stage, ('/Product/Animated',)), (49., 73.))
        second = self.network.createNode('mmv2_motion_retime')
        second.setInput(0, first)
        second.parm('outputrangemode').set(1)
        second.parmTuple('outputrange').deleteAllKeyframes()
        second.parmTuple('outputrange').set((0, 80))
        second.parm('rows').set(1)
        second.parm('target1').set('/Product/Animated')
        second.parm('start1').set(20)
        second.parm('duration1').set(40)
        self.assertEqual(second.evalParm('speed1'), .6)
        output = second.stage()
        self.assertFalse(second.errors(), second.errors())
        rotate = output.GetAttributeAtPath('/Product/Animated.xformOp:rotateZ')
        self.assertEqual(rotate.Get(20), 0.)
        self.assertEqual(rotate.Get(40), 540.)
        self.assertEqual(rotate.Get(60), 1080.)
        self.assertEqual(output.GetAttributeAtPath('/Product/Static.xformOp:translate').GetTimeSamples(), [])
        self.assertEqual(output.GetAttributeAtPath('/Product/Single.xformOp:rotateZ').GetTimeSamples(), [1.])

    def test_mm_layer_and_mm_stage_tab_visibility_and_target_only_parms(self):
        cat = hou.lopNodeTypeCategory()
        visible = {name for name, nt in cat.nodeTypes().items()
                   if ('mm' in name.lower() or 'mm' in nt.description().lower()) and not nt.hidden()}
        self.assertIn('mm_layer', visible)
        self.assertIn('mm_stage', visible)
        self.assertTrue(cat.nodeType('mmv2_motion_retime').hidden())
        self.assertTrue(cat.nodeType('mm_stage_merge').hidden())
        stage = hou.node('/stage') or hou.node('/').createNode('lopnet', 'stage')
        node = stage.createNode('mm_layer')
        node.parm('rows').set(1)
        visible_parms = [p.name() for p in node.parms() if not p.isHidden() and not p.parmTemplate().isHidden()]
        self.assertEqual(visible_parms, ['rows', 'target1'])
