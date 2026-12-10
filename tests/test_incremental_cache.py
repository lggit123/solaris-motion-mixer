import unittest
import os
import tempfile
from unittest import mock

import hou
from pxr import Sdf, Ts, Usd, UsdGeom

from motion_mixer_v2.motion import read_motion


def _xform_input_signature(source, stage, paths):
    snapshot = read_motion(stage, paths)
    if not snapshot.cacheable:
        return None, None
    return (source.sessionId(), snapshot.settings), {path: snapshot.digest((path,)) for path in snapshot.prims}


def _retime_input_signature(source, stage, rows, curves):
    paths = set(curves)
    paths.update(path for row in rows for path in row.paths)
    return _xform_input_signature(source, stage, paths)
from motion_mixer_v2 import final_pose, retime
from motion_mixer_v2.retime import Row, retime_layer
from test_retime_output_shear import scale_rotation_source


class IncrementalCacheTest(unittest.TestCase):
    def test_merge_reuses_only_unchanged_transform_inputs(self):
        network = hou.node('/stage').createNode('subnet', 'incremental_merge')
        self.addCleanup(network.destroy)
        a = network.createNode('pythonscript', 'base')
        b = network.createNode('pythonscript', 'extra')

        def code(end, point=0, collision=False):
            return f'''from pxr import Gf, Sdf, UsdGeom
s = hou.pwd().editableStage()
mesh = UsdGeom.Mesh.Define(s, '/P')
mesh.CreatePointsAttr([({point}, 0, 0)])
op = mesh.AddTranslateOp()
op.Set((0, 0, 0), 1)
op.Set(({end}, 0, 0), 4)
if {collision}:
    mesh.GetPrim().CreateAttribute('xformOp:transform:mmv2FinalPose', Sdf.ValueTypeNames.Matrix4d).Set(Gf.Matrix4d(1))
'''

        a.parm('python').set(code(3))
        b.parm('python').set(code(2))
        node = network.createNode('mm_stage_merge')
        node.setInput(0, a)
        node.setInput(1, b)
        node.parm('outputrangemode').set(1)
        node.parmTuple('outputrange').deleteAllKeyframes()
        node.parmTuple('outputrange').set((1, 4))
        stage = node.stage()
        self.assertIsNotNone(stage, node.errors())
        before = stage.GetAttributeAtPath('/P.xformOp:translate').Get(4)
        with mock.patch.object(final_pose, 'read_xforms', wraps=final_pose.read_xforms) as read:
            a.parm('python').set(code(3, point=1))
            stage = node.stage()
            self.assertIsNotNone(stage, node.errors())
            self.assertEqual(before, stage.GetAttributeAtPath('/P.xformOp:translate').Get(4))
            self.assertEqual(stage.GetPrimAtPath('/P').GetAttribute('points').Get()[0][0], 1)
            read.assert_not_called()
            a.parm('python').set(code(6, point=1))
            stage = node.stage()
            self.assertIsNotNone(stage, node.errors())
            self.assertNotEqual(before, stage.GetAttributeAtPath('/P.xformOp:translate').Get(4))
            self.assertTrue(read.called)
        a.parm('python').set(code(6, point=1, collision=True))
        stage = node.stage()
        self.assertIsNotNone(stage, node.errors())
        self.assertIn('xformOp:translate:mmv2FinalPose_2',
                      stage.GetAttributeAtPath('/P.xformOpOrder').Get())
        copy, = hou.copyNodesTo((node,), network)
        copy.setInput(0, a)
        copy.setInput(1, b)
        self.assertIsNotNone(copy.stage(), copy.errors())
        self.assertEqual(copy.cachedUserData('mmv2_merge_cache')[0][0], copy.sessionId())
        b.parm('python').set(code(2) + '''
UsdGeom.Xform.Define(s, '/Asset')
child = UsdGeom.Xform.Define(s, '/Asset/Child').AddTranslateOp()
child.Set((0, 0, 0), 1)
child.Set((1, 0, 0), 4)
instance = UsdGeom.Xform.Define(s, '/Instance').GetPrim()
instance.GetReferences().AddInternalReference('/Asset')
instance.SetInstanceable(True)
''')
        self.assertIsNone(node.stage())
        self.assertIn('/Instance/Child', '\n'.join(node.errors()))

    def test_transform_fingerprint_reuses_rows_and_detects_sample_changes(self):
        class Source:
            def sessionId(self): return 1
            def cookCount(self): return 1

        stage = Usd.Stage.CreateInMemory()
        parent = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp()
        mesh = UsdGeom.Mesh.Define(stage, '/P/M')
        op = mesh.AddTranslateOp()
        op.Set((0, 0, 0), 1)
        op.Set((1, 0, 0), 4)
        rows = [Row(('/P/M',), 1, 3)]
        settings, keys = _retime_input_signature(Source(), stage, rows, {})
        cache = {}
        first = retime_layer(stage, rows, 1, 4, 24, cache=cache, input_keys=keys).ExportToString()
        mesh.GetPointsAttr().Set([(1, 2, 3)])
        same_settings, same_keys = _retime_input_signature(Source(), stage, rows, {})
        self.assertEqual((settings, keys), (same_settings, same_keys))
        with mock.patch.object(retime, 'sample_op', wraps=retime.sample_op) as sample:
            reused = retime_layer(stage, rows, 1, 4, 24, cache=cache, input_keys=same_keys)
            self.assertEqual(first, reused.ExportToString())
            sample.assert_not_called()
        op.Set((3, 0, 0), 4)
        _, changed_keys = _retime_input_signature(Source(), stage, rows, {})
        self.assertNotEqual(keys['/P/M'], changed_keys['/P/M'])
        changed = retime_layer(stage, rows, 1, 4, 24, cache=cache, input_keys=changed_keys)
        self.assertNotEqual(first, changed.ExportToString())
        parent.Set((2, 0, 0))
        _, parent_keys = _retime_input_signature(Source(), stage, rows, {})
        self.assertNotEqual(changed_keys['/P'], parent_keys['/P'])

    def test_transform_fingerprint_tracks_partial_value_blocks(self):
        class Source:
            def sessionId(self): return 1
            def cookCount(self): return 1

        stage = Usd.Stage.CreateInMemory()
        attr = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp().GetAttr()
        attr.Set((0, 0, 0), 1)
        attr.Set((1, 0, 0), 2)
        rows = [Row(('/P',), 1, 1)]
        _, original = _retime_input_signature(Source(), stage, rows, {})
        attr.Set(Sdf.ValueBlock(), 2)
        self.assertIsNone(attr.Get(2))
        _, blocked = _retime_input_signature(Source(), stage, rows, {})
        self.assertNotEqual(original, blocked)
        attr.Set((1e-15, 0, 0), 1)
        _, changed = _retime_input_signature(Source(), stage, rows, {})
        self.assertNotEqual(blocked, changed)
        attr.Set((0, 0, 0), 1)
        attr.Set((1, 0, 0), 2)
        _, restored = _retime_input_signature(Source(), stage, rows, {})
        self.assertEqual(original, restored)

    def test_static_double_precision_changes_fingerprint(self):
        class Source:
            def sessionId(self): return 1

        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp()
        op.Set((1.0, 0, 0))
        rows = [Row(('/P',), 1, 1)]
        _, original = _retime_input_signature(Source(), stage, rows, {})
        op.Set((1.0 + 1e-15, 0, 0))
        _, changed = _retime_input_signature(Source(), stage, rows, {})
        self.assertNotEqual(original, changed)

    def test_changed_upstream_parent_rechecks_cached_shear(self):
        class Source:
            def sessionId(self): return 1

        stage = scale_rotation_source()
        parent = stage.GetAttributeAtPath('/P.xformOp:scale')
        parent.Set((1, 1, 1), 1)
        parent.Set((1, 1, 1), 2)
        rows = [Row(('/P/C',), 1, 3, reverse=True)]
        _, keys = _retime_input_signature(Source(), stage, rows, {})
        cache = {}
        retime_layer(stage, rows, 1, 4, 24, cache=cache, input_keys=keys)
        parent.Set((2, 1, 1), 1)
        parent.Set((2, 1, 1), 2)
        _, keys = _retime_input_signature(Source(), stage, rows, {})
        with self.assertRaisesRegex(ValueError, '/P/C'):
            retime_layer(stage, rows, 1, 4, 24, cache=cache, input_keys=keys)

    def test_session_opinions_disable_reuse(self):
        class Source:
            def sessionId(self): return 1
            def cookCount(self): return 1

        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp()
        op.Set((0, 0, 0), 1)
        op.Set((1, 0, 0), 2)
        rows = [Row(('/P',), 1, 1)]
        stage.SetEditTarget(stage.GetSessionLayer())
        op.Set((2, 0, 0), 2)
        self.assertEqual((None, None), _retime_input_signature(Source(), stage, rows, {}))
        op.Set((3, 0, 0), 2)
        self.assertEqual((None, None), _retime_input_signature(Source(), stage, rows, {}))

    def test_spline_and_value_clips_disable_reuse(self):
        class Source:
            def sessionId(self): return 1

        stage = Usd.Stage.CreateInMemory()
        prim = UsdGeom.Xform.Define(stage, '/P')
        attr = prim.AddRotateZOp().GetAttr()
        spline = Ts.Spline('float')
        spline.SetKnot(Ts.Knot(typeName='float', time=1, value=0))
        spline.SetKnot(Ts.Knot(typeName='float', time=2, value=1))
        attr.SetSpline(spline)
        rows = [Row(('/P',), 1, 1)]
        self.assertTrue(attr.HasSpline())
        self.assertEqual((None, None), _retime_input_signature(Source(), stage, rows, {}))
        stage = Usd.Stage.CreateInMemory()
        prim = UsdGeom.Xform.Define(stage, '/P').GetPrim()
        Usd.ClipsAPI(prim).SetClipAssetPaths([Sdf.AssetPath('clip.usd')])
        self.assertTrue(prim.HasAuthoredMetadata('clips'))
        self.assertEqual((None, None), _retime_input_signature(Source(), stage, rows, {}))

    def test_empty_curve_preserves_empty_attribute(self):
        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp()
        op.Set((0, 0, 0), 1)
        op.Set((1, 0, 0), 2)
        for trim in (False, True):
            patch = retime_layer(stage, [Row(('/P',), 1, 1)], 1, 2, 24,
                                 {'/P': []}, trim=trim, cache={})
            self.assertEqual(patch.ListTimeSamplesForPath('/P.xformOp:translate'), [])

    def test_upstream_animation_edit_changes_cached_node_output(self):
        network = hou.node('/stage').createNode('subnet', 'incremental_input')
        self.addCleanup(network.destroy)
        source = network.createNode('pythonscript')
        template = '''from pxr import UsdGeom
stage = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp()
op.Set((0, 0, 0), 1)
op.Set(({end}, 0, 0), 4)
'''
        source.parm('python').set(template.format(end=3))
        node = network.createNode('mmv2_motion_retime')
        node.setInput(0, source)
        node.parm('rows').set(1)
        node.setParms({'target1': '/P', 'start1': 1, 'duration1': 3})
        node.parm('outputrangemode').set(1)
        node.parmTuple('outputrange').deleteAllKeyframes()
        node.parmTuple('outputrange').set((1, 4))
        stage = node.stage()
        self.assertIsNotNone(stage, node.errors())
        self.assertEqual(stage.GetAttributeAtPath('/P.xformOp:translate').Get(4)[0], 3)
        source.parm('python').set(template.format(end=6))
        stage = node.stage()
        self.assertIsNotNone(stage, node.errors())
        self.assertEqual(stage.GetAttributeAtPath('/P.xformOp:translate').Get(4)[0], 6)

    def test_input_signature_detects_an_in_place_layer_edit(self):
        class Source:
            def sessionId(self):
                return 1

            def cookCount(self):
                return 1

        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp()
        op.Set((0, 0, 0), 1)
        op.Set((1, 0, 0), 2)
        signature = _xform_input_signature(Source(), stage, ('/P',))
        op.Set((2, 0, 0), 2)
        self.assertNotEqual(signature, _xform_input_signature(Source(), stage, ('/P',)))

    def test_file_layer_reload_and_dirty_edit_invalidate_signature(self):
        class Source:
            def sessionId(self): return 1
            def cookCount(self): return 1

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'source.usdc')
            stage = Usd.Stage.CreateNew(path)
            op = UsdGeom.Xform.Define(stage, '/P').AddTranslateOp()
            op.Set((1, 0, 0))
            stage.GetRootLayer().Save()
            signature = _xform_input_signature(Source(), stage, ('/P',))
            op.Set((2, 0, 0))
            self.assertNotEqual(signature, _xform_input_signature(Source(), stage, ('/P',)))
            stage.GetRootLayer().Reload(True)
            reloaded = _xform_input_signature(Source(), stage, ('/P',))
            self.assertEqual(signature, reloaded)
            stage.GetRootLayer().Reload(True)
            self.assertEqual(reloaded, _xform_input_signature(Source(), stage, ('/P',)))

    def test_file_change_then_reload_invalidates_again(self):
        class Source:
            def sessionId(self): return 1
            def cookCount(self): return 1

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'source.usdc')
            stage = Usd.Stage.CreateNew(path)
            UsdGeom.Xform.Define(stage, '/P').AddTranslateOp().Set((1, 0, 0))
            stage.GetRootLayer().Save()
            initial = _xform_input_signature(Source(), stage, ('/P',))
            replacement = Usd.Stage.CreateNew(os.path.join(directory, 'replacement.usdc'))
            UsdGeom.Xform.Define(replacement, '/P').AddTranslateOp().Set((2, 0, 0))
            replacement.GetRootLayer().Save()
            os.replace(replacement.GetRootLayer().realPath, path)
            changed_file = _xform_input_signature(Source(), stage, ('/P',))
            self.assertEqual(initial, changed_file)
            stage.GetRootLayer().Reload(True)
            self.assertNotEqual(changed_file, _xform_input_signature(Source(), stage, ('/P',)))
            self.assertEqual(stage.GetAttributeAtPath('/P.xformOp:translate').Get()[0], 2)

    def test_parent_edit_rechecks_child_for_shear(self):
        stage = scale_rotation_source()
        child = Row(('/P/C',), 1, 3)
        cache = {}
        valid = [Row(('/P',), 1, 3), child]
        retime_layer(stage, valid, 1, 4, 24, cache=cache)
        self.assertTrue(cache)
        invalid = [Row(('/P',), 1, 3, reverse=True), child]
        with self.assertRaisesRegex(ValueError, '/P/C'):
            retime_layer(stage, invalid, 1, 4, 24, cache=cache)
        expected = retime_layer(stage, valid, 1, 4, 24)
        self.assertEqual(retime_layer(stage, valid, 1, 4, 24, cache=cache).ExportToString(),
                         expected.ExportToString())
