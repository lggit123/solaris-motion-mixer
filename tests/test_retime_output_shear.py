import re
import unittest

import hou
import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

from motion_mixer_v2.retime import Row, retime_layer
from motion_mixer_v2.strings import tr


def scale_rotation_source(early_rotation=False):
    stage = Usd.Stage.CreateInMemory()
    scale = UsdGeom.Xform.Define(stage, '/P').AddScaleOp()
    rotate = UsdGeom.Xform.Define(stage, '/P/C').AddRotateZOp()
    for time, sx in ((1, 2), (2, 2), (3, 1), (4, 1)):
        scale.Set(Gf.Vec3f(sx, 1, 1), time)
        rotate.Set(45. if time == (1 if early_rotation else 4) else 0., time)
    return stage


def composed_output(source, patch):
    session = Sdf.Layer.CreateAnonymous()
    session.subLayerPaths = [source.GetSessionLayer().identifier, patch.identifier]
    output = Usd.Stage.Open(source.GetRootLayer(), session)
    output.SetInterpolationType(source.GetInterpolationType())
    return output


def shear_amount(stage, path, time):
    matrix = np.asarray(UsdGeom.Xformable(stage.GetPrimAtPath(path))
                        .ComputeLocalToWorldTransform(time))[:3, :3]
    axes = matrix / np.linalg.norm(matrix, axis=1, keepdims=True)
    products = axes @ axes.T
    np.fill_diagonal(products, 0)
    return np.max(np.abs(products))


class OutputShearTest(unittest.TestCase):
    def assert_shear_error(self, source, rows, first, last, path, fps=24):
        before = tuple(layer.ExportToString() for layer in source.GetLayerStack())
        with self.assertRaisesRegex(ValueError, '^' + re.escape(tr('sheared_matrix', path=path)) + '$'):
            retime_layer(source, rows, first, last, fps)
        self.assertEqual(tuple(layer.ExportToString() for layer in source.GetLayerStack()), before)

    def test_session_override_of_retimed_op_matches_real_lop_output(self):
        network = hou.node('/stage').createNode('subnet', 'brief7b_session')
        self.addCleanup(network.destroy)
        source = network.createNode('pythonscript', 'source')
        source.parm('python').set('''from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
scale = UsdGeom.Xform.Define(stage, '/P').AddScaleOp()
rotate = UsdGeom.Xform.Define(stage, '/P/C').AddRotateZOp()
for time, sx in ((1, 2), (2, 2), (3, 1), (4, 1)):
    scale.Set(Gf.Vec3f(sx, 1, 1), time)
    rotate.Set(0., time)
''')
        reference = network.createNode('pythonscript', 'reference')
        reference.setInput(0, source)
        owner = hou.node('/stage')
        layer_name = 'brief7b_session_override'
        self.addCleanup(owner.removePostLayer, layer_name)
        for rotation_frame in (1, 4):
            with self.subTest(rotation_frame=rotation_frame):
                with owner.editablePostLayer(layer_name, source) as post:
                    attr = post.stage().GetAttributeAtPath('/P/C.xformOp:rotateZ')
                    for time in range(1, 5):
                        attr.Set(45. if time == rotation_frame else 0., time)
                reference.parm('python').set(f'''stage = hou.pwd().editableStage()
attr = stage.GetAttributeAtPath('/P/C.xformOp:rotateZ')
for time in range(1, 5):
    attr.Set(45. if time == {5 - rotation_frame} else 0., time)
''')
                output = reference.stage()
                self.assertIsNotNone(output, reference.errors())
                expected = [45. if t == rotation_frame else 0. for t in range(1, 5)]
                self.assertEqual([output.GetAttributeAtPath('/P/C.xformOp:rotateZ').Get(t)
                                  for t in range(1, 5)], expected)
                authored = Sdf.Layer.CreateAnonymous()
                authored.TransferContent(reference.activeLayer())
                self.assertEqual([authored.QueryTimeSample('/P/C.xformOp:rotateZ', t)
                                  for t in range(1, 5)], expected[::-1])
                worlds = [np.asarray(UsdGeom.Xformable(output.GetPrimAtPath('/P/C'))
                                     .ComputeLocalToWorldTransform(t)) for t in range(1, 5)]
                sheared = max(shear_amount(output, '/P/C', t) for t in range(1, 5)) > 1e-6
                self.assertEqual(sheared, rotation_frame == 1)
                source_stage = source.stage()
                with self.subTest(check='composition helper'):
                    combined = composed_output(source_stage, authored)
                    self.assertEqual([combined.GetAttributeAtPath('/P/C.xformOp:rotateZ').Get(t)
                                      for t in range(1, 5)], expected)
                with self.subTest(check='shear validation'):
                    rows = [Row(('/P/C',), 1, 3, reverse=True)]
                    if sheared:
                        self.assert_shear_error(source_stage, rows, 1, 4, '/P/C')
                    else:
                        patch = retime_layer(source_stage, rows, 1, 4, 24)
                        combined = composed_output(source_stage, patch)
                        for t, world in enumerate(worlds, 1):
                            np.testing.assert_array_equal(
                                np.asarray(UsdGeom.Xformable(combined.GetPrimAtPath('/P/C'))
                                           .ComputeLocalToWorldTransform(t)), world)

    def test_retimed_rotation_under_animated_scale_creates_output_shear(self):
        source = scale_rotation_source()
        for time in np.linspace(1, 4, 31):
            self.assertLess(shear_amount(source, '/P/C', float(time)), 1e-6)
        self.assert_shear_error(source, [Row(('/P/C',), 1, 3, reverse=True)], 1, 4, '/P/C')

    def test_source_shear_removed_by_retime_is_accepted(self):
        source = scale_rotation_source(early_rotation=True)
        self.assertGreater(shear_amount(source, '/P/C', 1), .1)
        patch = retime_layer(source, [Row(('/P/C',), 1, 3, reverse=True)], 1, 4, 24)
        output = composed_output(source, patch)
        for time in np.linspace(1, 4, 31):
            self.assertLess(shear_amount(output, '/P/C', float(time)), 1e-6)
        self.assertEqual(output.GetAttributeAtPath('/P/C.xformOp:rotateZ').Get(4), 45.)

    def test_different_rows_use_all_rewritten_parent_samples(self):
        for parent_first in (True, False):
            with self.subTest(parent_first=parent_first):
                source = scale_rotation_source()
                rows = [Row(('/P',), 1, 3, reverse=True), Row(('/P/C',), 2, 2)]
                self.assert_shear_error(source, rows if parent_first else rows[::-1], 1, 4, '/P/C')

    def test_later_parent_row_removes_source_shear(self):
        source = scale_rotation_source(early_rotation=True)
        rows = [Row(('/P/C',), 1, 3), Row(('/P',), -2, 1)]
        patch = retime_layer(source, rows, 1, 4, 24)
        output = composed_output(source, patch)
        for time in (1., 2., 3., 4.):
            self.assertLess(shear_amount(output, '/P/C', time), 1e-6)
            self.assertEqual(output.GetAttributeAtPath('/P.xformOp:scale').Get(time), Gf.Vec3f(1))

    def test_reset_child_under_sheared_parent_is_accepted(self):
        source = Usd.Stage.CreateInMemory()
        matrix = Gf.Matrix4d(1)
        matrix[0, 1] = .5
        UsdGeom.Xform.Define(source, '/P').AddTransformOp().Set(matrix)
        child = UsdGeom.Xform.Define(source, '/P/C')
        child.SetResetXformStack(True)
        rotate = child.AddRotateZOp()
        rotate.Set(0., 1)
        rotate.Set(45., 4)
        patch = retime_layer(source, [Row(('/P/C',), 1, 3, reverse=True)], 1, 4, 24)
        output = composed_output(source, patch)
        self.assertTrue(UsdGeom.Xformable(output.GetPrimAtPath('/P/C')).GetResetXformStack())
        for time in (1., 2., 3., 4.):
            self.assertLess(shear_amount(output, '/P/C', time), 1e-6)

    def test_opless_mesh_checks_rewritten_ancestor_world(self):
        source = scale_rotation_source()
        UsdGeom.Mesh.Define(source, '/P/C/Mesh')
        rows = [Row(('/P/C/Mesh',), 1, 3), Row(('/P/C',), 1, 3, reverse=True)]
        self.assert_shear_error(source, rows, 1, 4, '/P/C')
        source = scale_rotation_source(early_rotation=True)
        UsdGeom.Mesh.Define(source, '/P/C/Mesh')
        self.assert_shear_error(source, [rows[0]], 1, 4, '/P/C/Mesh')
        # A reset on the mesh excludes its sheared ancestors from this target's world.
        UsdGeom.Xformable(source.GetPrimAtPath('/P/C/Mesh')).SetResetXformStack(True)
        patch = retime_layer(source, [rows[0]], 1, 4, 24)
        self.assertEqual(len(patch.rootPrims), 0)

    def test_source_subframe_on_unretimed_ancestor_is_checked(self):
        source = Usd.Stage.CreateInMemory()
        source.SetTimeCodesPerSecond(48)
        scale = UsdGeom.Xform.Define(source, '/P').AddScaleOp()
        for time, sx in ((2., 1), (3., 2), (4., 1)):
            scale.Set(Gf.Vec3f(sx, 1, 1), time)
        rotate = UsdGeom.Xform.Define(source, '/P/C').AddRotateZOp()
        rotate.Set(45.)
        self.assertLess(shear_amount(source, '/P/C', 2), 1e-6)
        self.assertLess(shear_amount(source, '/P/C', 4), 1e-6)
        self.assert_shear_error(source, [Row(('/P/C',), 1, 1)], 1, 2, '/P/C')

    def test_first_error_uses_scene_order_across_rows(self):
        source = Usd.Stage.CreateInMemory()
        matrix = Gf.Matrix4d(1)
        matrix[0, 1] = .5
        for path in ('/Z', '/A'):
            UsdGeom.Xform.Define(source, path).AddTransformOp().Set(matrix)
        self.assert_shear_error(source, [Row(('/A',), 1, 1), Row(('/Z',), 1, 1)], 1, 2, '/Z')

    def test_session_opinions_and_held_interpolation_are_preserved(self):
        source = Usd.Stage.CreateInMemory()
        source.SetInterpolationType(Usd.InterpolationTypeHeld)
        UsdGeom.Xform.Define(source, '/P')
        rotate = UsdGeom.Xform.Define(source, '/P/C').AddRotateZOp()
        rotate.Set(0., 1)
        rotate.Set(90., 3)
        source.SetEditTarget(source.GetSessionLayer())
        UsdGeom.Xform.Define(source, '/P').AddScaleOp().Set(Gf.Vec3f(2, 1, 1))
        UsdGeom.Mesh.Define(source, '/P/C/Mesh')
        patch = retime_layer(source, [Row(('/P/C', '/P/C/Mesh'), 1, 2)], 1, 3, 24)
        output = composed_output(source, patch)
        for time in (1., 2., 3.):
            self.assertLess(shear_amount(output, '/P/C/Mesh', time), 1e-6)
        source.SetInterpolationType(Usd.InterpolationTypeLinear)
        self.assert_shear_error(source, [Row(('/P/C/Mesh',), 1, 2)], 1, 3, '/P/C/Mesh')

    def test_shear_threshold_on_matrix_op(self):
        for amount, rejected in ((0.999e-6, False), (1.001e-6, True)):
            with self.subTest(amount=amount):
                source = Usd.Stage.CreateInMemory()
                matrix = Gf.Matrix4d(1)
                matrix[0, 1] = amount
                UsdGeom.Xform.Define(source, '/P').AddTransformOp().Set(matrix)
                rows = [Row(('/P',), 1, 1)]
                if rejected:
                    self.assert_shear_error(source, rows, 1, 2, '/P')
                else:
                    retime_layer(source, rows, 1, 2, 24)

    def test_session_override_at_nondefault_time_code_rate(self):
        source = Usd.Stage.CreateInMemory()
        source.SetTimeCodesPerSecond(48)
        UsdGeom.Xform.Define(source, '/P').AddScaleOp().Set(Gf.Vec3f(2, 1, 1))
        rotate = UsdGeom.Xform.Define(source, '/P/C').AddRotateZOp()
        rotate.Set(0., 2)
        rotate.Set(90., 6)
        source.SetEditTarget(source.GetSessionLayer())
        rotate.Set(45., 2)
        rotate.Set(0., 6)
        rows = [Row(('/P/C',), 1, 2, reverse=True)]
        self.assert_shear_error(source, rows, 1, 3, '/P/C')
        rotate.Set(0., 2)
        patch = retime_layer(source, rows, 1, 3, 24)
        output = composed_output(source, patch)
        self.assertEqual(output.GetAttributeAtPath('/P/C.xformOp:rotateZ').Get(2), 0.)
        self.assertLess(shear_amount(output, '/P/C', 2), 1e-6)

    def test_actual_node_errors_without_partial_output_after_success(self):
        network = hou.node('/stage').createNode('subnet', 'brief7_test')
        self.addCleanup(network.destroy)
        source = network.createNode('pythonscript', 'source')
        source.parm('python').set('''from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
scale = UsdGeom.Xform.Define(stage, '/P').AddScaleOp()
rotate = UsdGeom.Xform.Define(stage, '/P/C').AddRotateZOp()
for time, sx in ((1, 2), (2, 2), (3, 1), (4, 1)):
    scale.Set(Gf.Vec3f(sx, 1, 1), time)
    rotate.Set(45. if time == 4 else 0., time)
''')
        node = network.createNode('mmv2_motion_retime')
        node.setInput(0, source)
        node.parm('rows').set(1)
        node.parm('target1').set('/P/C')
        node.parm('start1').set(1)
        node.parm('duration1').set(3)
        node.parm('outputrangemode').set(1)
        node.parmTuple('outputrange').deleteAllKeyframes()
        node.parmTuple('outputrange').set((1, 4))
        self.assertIsNotNone(node.stage())
        before = source.stage().ExportToString()
        node.parm('reverse1').set(True)
        self.assertIsNone(node.stage())
        self.assertIn(tr('sheared_matrix', path='/P/C'), '\n'.join(node.errors()))
        self.assertEqual(source.stage().ExportToString(), before)
        node.parm('reverse1').set(False)
        self.assertIsNotNone(node.stage())
        self.assertFalse(node.errors())
