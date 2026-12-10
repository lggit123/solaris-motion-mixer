import unittest
import re
import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom
from motion_mixer_v2.final_pose import read_xforms, merge_layer
from motion_mixer_v2.strings import tr


def merged(stages, first=0, last=4, fps=24):
    patch = merge_layer([read_xforms(s, first, last, fps, base=i == 0)
                         for i, s in enumerate(stages)], first, last, fps)
    session = Sdf.Layer.CreateAnonymous()
    session.subLayerPaths = [patch.identifier]
    return Usd.Stage.Open(stages[0].GetRootLayer(), session)


def translate(stage, path, values):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateOp()
    for time, value in values:
        op.Set(Gf.Vec3d(*value), time)
    return op


class MergeStackTest(unittest.TestCase):
    def test_each_reserved_name_reserves_the_whole_suffix(self):
        for kind, type_name in (('transform', Sdf.ValueTypeNames.Matrix4d),
                                ('translate', Sdf.ValueTypeNames.Double3),
                                ('orient', Sdf.ValueTypeNames.Quatd),
                                ('scale', Sdf.ValueTypeNames.Double3)):
            with self.subTest(kind=kind):
                base, upper = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
                prim = UsdGeom.Xform.Define(base, '/P').GetPrim()
                prim.CreateAttribute(f'xformOp:{kind}:mmv2FinalPose', type_name)
                translate(upper, '/P', [(0, (0, 0, 0)), (4, (4, 0, 0))])
                output = merged([base, upper])
                order = output.GetPrimAtPath('/P').GetAttribute('xformOpOrder').Get()
                self.assertEqual(list(order), [f'xformOp:{name}:mmv2FinalPose_2'
                                              for name in ('translate', 'orient', 'scale')])

    def test_sheared_delta_uses_matrix_for_whole_prim(self):
        base, upper = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        xform = UsdGeom.Xform.Define(base, '/P')
        xform.AddScaleOp().Set((2, 1, 1))
        rotate = UsdGeom.Xform.Define(upper, '/P').AddRotateZOp()
        rotate.Set(0, 0)
        rotate.Set(45, 4)
        output = merged([base, upper])
        prim = output.GetPrimAtPath('/P')
        self.assertTrue(prim.HasAttribute('xformOp:transform:mmv2FinalPose'))
        self.assertFalse(prim.HasAttribute('xformOp:orient:mmv2FinalPose'))

    def test_unmerged_static_invalid_transforms_are_unchanged(self):
        matrices = (
            Gf.Matrix4d().SetScale(Gf.Vec3d(-1, 1, 1)),
            Gf.Matrix4d(1, .5, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1),
            Gf.Matrix4d().SetScale(Gf.Vec3d(0, 1, 1)),
        )
        for matrix in matrices:
            with self.subTest(matrix=matrix):
                base, other = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
                UsdGeom.Xform.Define(base, '/Unchanged').AddTransformOp().Set(matrix)
                translate(base, '/Animated', [(0, (0, 0, 0)), (4, (4, 0, 0))])
                before = base.GetRootLayer().ExportToString()
                output = merged([base, other])
                self.assertEqual(UsdGeom.Xformable(output.GetPrimAtPath('/Unchanged'))
                                 .GetLocalTransformation(2), matrix)
                self.assertFalse(output.GetPrimAtPath('/Unchanged')
                                 .GetAttribute('xformOp:transform:mmv2FinalPose'))
                self.assertEqual(base.GetRootLayer().ExportToString(), before)
                translate(other, '/Unchanged', [(0, (0, 0, 0)), (4, (4, 0, 0))])
                with self.assertRaisesRegex(ValueError, '/Unchanged'):
                    merged([base, other])

    def test_instance_roots_merge_their_own_animation(self):
        stages = [Usd.Stage.CreateInMemory() for _ in range(2)]
        for stage, values in zip(stages, ((10, 14), (100, 108))):
            UsdGeom.Xform.Define(stage, '/Asset')
            UsdGeom.Cube.Define(stage, '/Asset/Child')
            root = UsdGeom.Xform.Define(stage, '/Instance').GetPrim()
            root.GetReferences().AddInternalReference('/Asset')
            root.SetInstanceable(True)
            translate(stage, '/Instance', [(0, (values[0], 0, 0)), (4, (values[1], 0, 0))])
            self.assertTrue(root.IsInstance())
        output = merged(stages)
        root = output.GetPrimAtPath('/Instance')
        self.assertTrue(root.IsInstance())
        self.assertTrue(output.GetPrimAtPath('/Instance/Child').IsInstanceProxy())
        self.assertEqual([UsdGeom.Xformable(root).GetLocalTransformation(f)[3][0]
                          for f in range(5)], [10, 13, 16, 19, 22])

    def test_animated_instance_contents_raise_on_every_input(self):
        for animated_input in (0, 1):
            with self.subTest(animated_input=animated_input):
                stages = [Usd.Stage.CreateInMemory() for _ in range(2)]
                stage = stages[animated_input]
                UsdGeom.Xform.Define(stage, '/Asset')
                translate(stage, '/Asset/Child', [(0, (0, 0, 0)), (4, (4, 0, 0))])
                root = UsdGeom.Xform.Define(stage, '/Instance').GetPrim()
                root.GetReferences().AddInternalReference('/Asset')
                root.SetInstanceable(True)
                self.assertTrue(stage.GetPrimAtPath('/Instance/Child').IsInstanceProxy())
                before = stage.GetRootLayer().ExportToString()
                message = tr('instance_pose', path='/Instance/Child')
                with self.assertRaisesRegex(ValueError, '^' + re.escape(message) + '$'):
                    merged(stages)
                self.assertEqual(stage.GetRootLayer().ExportToString(), before)

    def test_static_instance_proxy_cannot_be_animated_by_another_input(self):
        base, other = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        UsdGeom.Xform.Define(base, '/Asset')
        translate(base, '/Asset/Child', [(Usd.TimeCode.Default(), (3, 0, 0))])
        root = UsdGeom.Xform.Define(base, '/Instance').GetPrim()
        root.GetReferences().AddInternalReference('/Asset')
        root.SetInstanceable(True)
        self.assertTrue(base.GetPrimAtPath('/Instance/Child').IsInstanceProxy())
        output = merged([base, other])
        self.assertTrue(output.GetPrimAtPath('/Instance').IsInstance())
        translate(other, '/Instance/Child', [(0, (0, 0, 0)), (4, (4, 0, 0))])
        with self.assertRaisesRegex(ValueError, '/Instance/Child'):
            merged([base, other])

    def test_detached_nonbase_data_contains_only_animation(self):
        stage = Usd.Stage.CreateInMemory()
        translate(stage, '/Static', [(Usd.TimeCode.Default(), (3, 0, 0))])
        op = translate(stage, '/Animated', [(0, (10, 0, 0)), (4, (14, 0, 0))])
        base = read_xforms(stage, 0, 4, 24)
        other = read_xforms(stage, 0, 4, 24, base=False)
        self.assertEqual(set(other.prims), {'/Animated'})
        self.assertEqual(base.prims['/Static'].local.shape, (1, 4, 4))
        self.assertEqual(base.prims['/Animated'].local.shape, (5, 4, 4))
        self.assertTrue(base.prims['/Animated'].baked_ops)
        self.assertTrue(base.prims['/Animated'].attribute_names)
        self.assertEqual(other.prims['/Animated'].baked_ops, ())
        self.assertEqual(other.prims['/Animated'].attribute_names, frozenset())
        op.Set(Gf.Vec3d(999, 0, 0), 4)
        np.testing.assert_array_equal(other.prims['/Animated'].local[:, 3, 0], [10, 11, 12, 13, 14])

    def test_three_inputs_stack_noncommuting_local_changes_in_index_order(self):
        stages = [Usd.Stage.CreateInMemory() for _ in range(3)]
        translate(stages[0], '/P', [(0, (10, 0, 0)), (4, (14, 0, 0))])
        xf = UsdGeom.Xform.Define(stages[1], '/P')
        xf.AddTranslateOp().Set(Gf.Vec3d(100, 0, 0))
        rotate = xf.AddRotateZOp()
        rotate.Set(0., 1)
        rotate.Set(90., 3)
        translate(stages[2], '/P', [(2, (0, 50, 0)), (4, (2, 50, 0))])
        output = merged(stages)
        expected = [
            [[1,0,0,0],[0,1,0,0],[0,0,1,0],[10,0,0,1]],
            [[1,0,0,0],[0,1,0,0],[0,0,1,0],[11,0,0,1]],
            [[2**-.5,2**-.5,0,0],[-2**-.5,2**-.5,0,0],[0,0,1,0],[12,0,0,1]],
            [[0,1,0,0],[-1,0,0,0],[0,0,1,0],[13,1,0,1]],
            [[0,1,0,0],[-1,0,0,0],[0,0,1,0],[14,2,0,1]],
        ]
        for frame, matrix in enumerate(expected):
            actual = UsdGeom.Xformable(output.GetPrimAtPath('/P')).GetLocalTransformation(frame)
            np.testing.assert_allclose(actual, matrix, atol=1e-12, rtol=0)
        swapped = merged([stages[0], stages[2], stages[1]])
        self.assertAlmostEqual(UsdGeom.Xformable(swapped.GetPrimAtPath('/P')).GetLocalTransformation(4)[3][0], 16)
        self.assertAlmostEqual(UsdGeom.Xformable(swapped.GetPrimAtPath('/P')).GetLocalTransformation(4)[3][1], 0)

    def test_ignores_static_inputs_and_uses_first_animated_input_absolute_pose(self):
        base, other = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        translate(base, '/Animated', [(0,(0,0,0)),(4,(4,0,0))])
        translate(other, '/Animated', [(Usd.TimeCode.Default(),(999,0,0))])
        translate(base, '/Static', [(Usd.TimeCode.Default(),(7,0,0))])
        translate(other, '/Static', [(1,(999,0,0))])
        translate(base, '/UpperOnly', [(Usd.TimeCode.Default(),(50,0,0))])
        translate(other, '/UpperOnly', [(1,(10,0,0)),(3,(14,0,0))])
        output = merged([base, other])
        for path, expected in (('/Animated',[0,1,2,3,4]),('/Static',[7]*5),('/UpperOnly',[10,10,12,14,14])):
            self.assertEqual([UsdGeom.Xformable(output.GetPrimAtPath(path)).GetLocalTransformation(f)[3][0] for f in range(5)], expected)

    def test_missing_and_inactive_prims_keep_input0_topology(self):
        stages = [Usd.Stage.CreateInMemory() for _ in range(3)]
        translate(stages[0], '/P', [(Usd.TimeCode.Default(),(5,0,0))])
        translate(stages[2], '/P', [(0,(1,0,0)),(4,(9,0,0))])
        translate(stages[1], '/OnlyOther', [(0,(2,0,0)),(4,(6,0,0))])
        translate(stages[1], '/OnlyStaticOther', [(Usd.TimeCode.Default(),(7,0,0))])
        translate(stages[0], '/Inactive', [(0,(0,0,0)),(4,(8,0,0))])
        stages[0].GetPrimAtPath('/Inactive').SetActive(False)
        translate(stages[1], '/Inactive', [(0,(10,0,0)),(4,(20,0,0))])
        translate(stages[0], '/Active', [(0,(0,0,0)),(4,(4,0,0))])
        translate(stages[1], '/Active', [(0,(50,0,0)),(4,(90,0,0))])
        stages[1].GetPrimAtPath('/Active').SetActive(False)
        output = merged(stages)
        self.assertEqual(UsdGeom.Xformable(output.GetPrimAtPath('/Active')).GetLocalTransformation(4)[3][0],4)
        self.assertEqual(UsdGeom.Xformable(output.GetPrimAtPath('/P')).GetLocalTransformation(4)[3][0],9)
        self.assertFalse(output.GetPrimAtPath('/OnlyOther'))
        self.assertFalse(output.GetPrimAtPath('/OnlyStaticOther'))
        self.assertFalse(output.GetPrimAtPath('/Inactive').IsActive())
        self.assertEqual([str(p.GetPath()) for p in output.TraverseAll()], [str(p.GetPath()) for p in stages[0].TraverseAll()])

    def test_preserves_pivot_inverse_reset_and_time_code_rate(self):
        base, other = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        base.SetTimeCodesPerSecond(48)
        other.SetTimeCodesPerSecond(24)
        xf = UsdGeom.Xform.Define(base, '/P')
        xf.SetResetXformStack(True)
        xf.AddTranslateOp(opSuffix='pivot').Set(Gf.Vec3d(1,0,0))
        rotate = xf.AddRotateZOp()
        rotate.Set(0.,0)
        rotate.Set(90.,8)
        xf.AddTranslateOp(opSuffix='pivot', isInverseOp=True)
        original = tuple(xf.GetXformOpOrderAttr().Get())
        output=merged([base,other])
        result=UsdGeom.Xformable(output.GetPrimAtPath('/P'))
        self.assertEqual(tuple(result.GetXformOpOrderAttr().Get())[:-3], original)
        self.assertTrue(result.GetResetXformStack())
        self.assertEqual(result.GetPrim().GetAttribute('xformOp:rotateZ').GetTimeSamples(), [0,2,4,6,8])
        np.testing.assert_allclose(result.GetLocalTransformation(8), [[0,1,0,0],[-1,0,0,0],[0,0,1,0],[1,-1,0,1]],atol=1e-12)

    def test_reference_uses_true_first_sample_outside_output_range(self):
        base, other = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        translate(base, '/P', [(0,(10,0,0)), (10,(20,0,0))])
        translate(other, '/P', [(0,(100,0,0)), (10,(120,0,0))])
        output = merged([base, other], first=5, last=7)
        self.assertEqual([UsdGeom.Xformable(output.GetPrimAtPath('/P')).GetLocalTransformation(f)[3][0]
                          for f in (5,6,7)], [25,28,31])

    def test_existing_unused_op_name_is_not_overwritten(self):
        base, other = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        translate(base, '/P', [(0,(0,0,0)), (4,(4,0,0))])
        prim = base.GetPrimAtPath('/P')
        prim.CreateAttribute('xformOp:transform:mmv2FinalPose', Sdf.ValueTypeNames.Matrix4d).Set(Gf.Matrix4d(2))
        output = merged([base, other])
        result = output.GetPrimAtPath('/P')
        self.assertEqual(result.GetAttribute('xformOp:transform:mmv2FinalPose').Get(), Gf.Matrix4d(2))
        self.assertEqual(result.GetAttribute('xformOp:translate:mmv2FinalPose_2').GetTimeSamples(), [0,1,2,3,4])

    def test_invalid_local_matrices_rejected_without_modifying_input(self):
        for matrix in (Gf.Matrix4d(1, .5, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1), Gf.Matrix4d().SetScale(Gf.Vec3d(0,1,1))):
            base,other=Usd.Stage.CreateInMemory(),Usd.Stage.CreateInMemory()
            op=UsdGeom.Xform.Define(base,'/Bad').AddTransformOp()
            op.Set(matrix,0); op.Set(matrix,4)
            before=base.GetRootLayer().ExportToString()
            with self.assertRaisesRegex(ValueError,'/Bad'):
                merged([base,other])
            self.assertEqual(base.GetRootLayer().ExportToString(),before)
