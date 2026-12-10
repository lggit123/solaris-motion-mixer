import unittest

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

from motion_mixer_v2.final_pose import merge_layer, read_xforms
from motion_mixer_v2.retime import Row, action_range, retime_layer


def compose(source, patch):
    session = Sdf.Layer.CreateAnonymous()
    session.subLayerPaths = [patch.identifier]
    return Usd.Stage.Open(source.GetRootLayer(), session)


def animated_stage():
    stage = Usd.Stage.CreateInMemory()
    op = UsdGeom.Xform.Define(stage, '/P').AddTranslateXOp()
    op.Set(0., 0)
    op.Set(10., 10)
    return stage


class TrimHoldsTest(unittest.TestCase):
    def test_merge_window_ignores_quaternion_sign_changes(self):
        base, upper = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(base, '/P').AddOrientOp(UsdGeom.XformOp.PrecisionDouble)
        quat = Gf.Rotation(Gf.Vec3d(1, 2, 3), 45).GetQuat()
        for frame, value in ((0, quat), (1, -quat), (2, quat), (3, -quat)):
            op.Set(value, frame)
        UsdGeom.Xform.Define(upper, '/P')
        patch = merge_layer([read_xforms(base, 0, 3, 24),
                             read_xforms(upper, 0, 3, 24, base=False)], 0, 3, 24)
        output = compose(base, patch)
        for name in ('xformOp:orient', 'xformOp:translate:mmv2FinalPose',
                     'xformOp:orient:mmv2FinalPose', 'xformOp:scale:mmv2FinalPose'):
            self.assertEqual(output.GetPrimAtPath('/P').GetAttribute(name).GetTimeSamples(), [0])

    def check_values(self, stage, expected):
        attr = stage.GetAttributeAtPath('/P.xformOp:translateX')
        np.testing.assert_allclose([attr.Get(f) for f in range(len(expected))], expected,
                                   rtol=0, atol=1e-12)
        return attr

    def test_retime_holds_and_chained_action_range(self):
        source = animated_stage()
        output = compose(source, retime_layer(source, [Row(('/P',), 3, 4)], 0, 10, 24))
        attr = self.check_values(output, [0, 0, 0, 0, 2.5, 5, 7.5, 10, 10, 10, 10])
        self.assertEqual(attr.GetTimeSamples(), list(range(3, 8)))
        self.assertEqual(action_range(output, ('/P',)), (3, 7))
        chained = compose(output, retime_layer(output, [Row(('/P',), 1, 8)], 0, 10, 24))
        self.check_values(chained, [0, 0, 1.25, 2.5, 3.75, 5, 6.25, 7.5, 8.75, 10, 10])

    def test_retime_hold_off_keeps_passthrough_motion(self):
        source = animated_stage()
        output = compose(source, retime_layer(source, [Row(('/P',), 3, 4, pre_hold=False,
                                                            post_hold=False)], 0, 10, 24))
        attr = self.check_values(output, [0, 1, 2, 0, 2.5, 5, 7.5, 10, 8, 9, 10])
        self.assertEqual(attr.GetTimeSamples(), list(range(11)))

    def test_constant_written_prim_has_one_sample(self):
        source = animated_stage()
        op = UsdGeom.Xformable(source.GetPrimAtPath('/P')).GetOrderedXformOps()[0]
        op.Set(0., 10)
        output = compose(source, retime_layer(source, [Row(('/P',), 3, 4)], 0, 10, 24))
        attr = self.check_values(output, [0] * 11)
        self.assertEqual(attr.GetTimeSamples(), [0])
        self.assertEqual(action_range(output, ('/P',)), (0, 0))

    def test_unrowed_time_curve_moves_inside_original_hold(self):
        source = animated_stage()
        mapped = [0, 0, 0, 0, 2, 4, 6, 8, 10, 10, 10]
        output = compose(source, retime_layer(source, [], 0, 10, 24, curves={'/P': mapped}))
        attr = self.check_values(output, mapped)
        self.assertEqual(attr.GetTimeSamples(), list(range(3, 9)))

    def test_merge_middle_motion_and_union_of_written_ops(self):
        base = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(base, '/P').AddTranslateXOp()
        for t, value in ((0, 0), (2, 0), (4, 2), (10, 2)):
            op.Set(value, t)
        upper = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(upper, '/P').AddTranslateYOp()
        for t, value in ((0, 0), (6, 0), (8, 2), (10, 2)):
            op.Set(value, t)
        inputs = [read_xforms(s, 0, 10, 24, base=i == 0) for i, s in enumerate((base, upper))]
        output = compose(base, merge_layer(inputs, 0, 10, 24))
        prim = output.GetPrimAtPath('/P')
        for name in ('xformOp:translateX', 'xformOp:translate:mmv2FinalPose', 'xformOp:orient:mmv2FinalPose', 'xformOp:scale:mmv2FinalPose'):
            self.assertEqual(prim.GetAttribute(name).GetTimeSamples(), list(range(2, 9)))
        xf = UsdGeom.Xformable(prim)
        for f in range(11):
            matrix = xf.GetLocalTransformation(f)
            self.assertAlmostEqual(matrix[3][0], min(max(f - 2, 0), 2))
            self.assertAlmostEqual(matrix[3][1], min(max(f - 6, 0), 2))


if __name__ == '__main__':
    unittest.main()
