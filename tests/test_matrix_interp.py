import unittest

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

from motion_mixer_v2.retime import Row, Segment, retime_layer
from motion_mixer_v2.motion import read_motion, sample_op
from motion_mixer_v2.final_pose import merge_layer, read_xforms


class MatrixInterpolationTest(unittest.TestCase):
    def test_cut_rotation_preserves_scale_and_samples(self):
        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTransformOp()
        for time, angle in ((1, 0), (2, 90), (3, 180)):
            op.Set(Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), angle)), time)
        row = Row(('/P',), 1, 4, segments=(Segment(1, 2, 0, .5), Segment(3, 2, .5, 1)))
        patch = retime_layer(stage, [row], 1, 5, 24, trim=False)
        path = op.GetAttr().GetPath()
        for frame in range(1, 6):
            actual = patch.QueryTimeSample(path, frame)
            expected = Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 45 * (frame - 1)))
            np.testing.assert_allclose(np.asarray(actual), np.asarray(expected), atol=1e-9)
            np.testing.assert_allclose(np.linalg.norm(np.asarray(actual)[:3, :3], axis=1), 1, atol=1e-9)
            if frame % 2:
                self.assertEqual(np.asarray(actual).tobytes(), np.asarray(op.Get((frame + 1) / 2)).tobytes())

    def test_time_curve_and_held_interpolation(self):
        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTransformOp()
        op.Set(Gf.Matrix4d(1), 1)
        op.Set(Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 90)), 2)
        path = op.GetAttr().GetPath()
        patch = retime_layer(stage, [], 1, 3, 24, {'/P': [0, 1.5, 3]}, trim=False)
        expected = Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 45))
        np.testing.assert_allclose(patch.QueryTimeSample(path, 2), expected, atol=1e-9)
        self.assertEqual(patch.QueryTimeSample(path, 1), op.Get(1))
        self.assertEqual(patch.QueryTimeSample(path, 3), op.Get(2))
        stage.SetInterpolationType(Usd.InterpolationTypeHeld)
        patch = retime_layer(stage, [], 1, 3, 24, {'/P': [0, 1.5, 3]}, trim=False)
        self.assertEqual(patch.QueryTimeSample(path, 2), op.Get(1))

    def test_merge_then_cut(self):
        base, upper = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        base_op = UsdGeom.Xform.Define(base, '/P').AddTranslateOp()
        base_op.Set((0, 0, 0), 1)
        base_op.Set((0, 0, 0), 3)
        rotate = UsdGeom.Xform.Define(upper, '/P').AddRotateZOp()
        rotate.Set(0, 1)
        rotate.Set(180, 3)
        merge = merge_layer([read_xforms(base, 1, 3, 24),
                             read_xforms(upper, 1, 3, 24, base=False)], 1, 3, 24, trim=False)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [merge.identifier]
        stage = Usd.Stage.Open(base.GetRootLayer(), session)
        path = Sdf.Path('/P.xformOp:orient:mmv2FinalPose')
        self.assertTrue(stage.GetAttributeAtPath(path))
        row = Row(('/P',), 1, 4, segments=(Segment(1, 2, 0, .5), Segment(3, 2, .5, 1)))
        patch = retime_layer(stage, [row], 1, 5, 24, trim=False)
        session.subLayerPaths = [patch.identifier, merge.identifier]
        output = Usd.Stage.Open(base.GetRootLayer(), session)
        for frame in range(1, 6):
            actual = UsdGeom.Xformable(output.GetPrimAtPath('/P')).GetLocalTransformation(frame)
            expected = Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 45 * (frame - 1)))
            np.testing.assert_allclose(actual, expected, atol=1e-9)
            np.testing.assert_allclose(np.linalg.norm(np.asarray(actual)[:3, :3], axis=1), 1, atol=1e-9)

    def test_merge_quaternions_cross_180_in_same_hemisphere(self):
        base, source = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        UsdGeom.Xform.Define(base, '/P')
        op = UsdGeom.Xform.Define(source, '/P').AddRotateZOp()
        for frame, angle in ((1, 160), (2, 190), (3, 220)):
            op.Set(angle, frame)
        patch = merge_layer([read_xforms(base, 1, 3, 24),
                             read_xforms(source, 1, 3, 24, base=False)], 1, 3, 24, trim=False)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        stage = Usd.Stage.Open(base.GetRootLayer(), session)
        orient = stage.GetAttributeAtPath('/P.xformOp:orient:mmv2FinalPose')
        self.assertGreaterEqual(Gf.Dot(orient.Get(1), orient.Get(2)), 0)
        self.assertGreaterEqual(Gf.Dot(orient.Get(2), orient.Get(3)), 0)
        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/P'))
        for frame in (1.5, 2.5):
            expected = Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 160 + 30 * (frame - 1)))
            np.testing.assert_allclose(xf.GetLocalTransformation(frame), expected, atol=1e-12)

    def test_merge_arbitrary_axis_half_frames_follow_source_slerp(self):
        base, source = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        UsdGeom.Xform.Define(base, '/P')
        op = UsdGeom.Xform.Define(source, '/P').AddOrientOp(UsdGeom.XformOp.PrecisionDouble)
        quats = [Gf.Rotation(Gf.Vec3d(*axis).GetNormalized(), angle).GetQuat()
                 for axis, angle in (((1, 2, 3), 110), ((-2, 1, 3), 175), ((3, -2, 1), 140))]
        for frame, quat in enumerate(quats, 1):
            op.Set(quat, frame)
        patch = merge_layer([read_xforms(base, 1, 3, 24),
                             read_xforms(source, 1, 3, 24, base=False)], 1, 3, 24, trim=False)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        stage = Usd.Stage.Open(base.GetRootLayer(), session)
        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/P'))
        for frame in (1, 2):
            expected = Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Slerp(.5, quats[frame - 1], quats[frame])))
            np.testing.assert_allclose(xf.GetLocalTransformation(frame + .5), expected, atol=1e-12)

    def test_merge_then_merge_retains_rotation_at_half_frames(self):
        base, source, extra = (Usd.Stage.CreateInMemory() for _ in range(3))
        UsdGeom.Xform.Define(base, '/P')
        rotate = UsdGeom.Xform.Define(source, '/P').AddRotateZOp()
        move = UsdGeom.Xform.Define(extra, '/P').AddTranslateOp()
        for frame, angle in ((1, 0), (2, 60), (3, 120)):
            rotate.Set(angle, frame)
            move.Set((frame - 1, 0, 0), frame)
        first = merge_layer([read_xforms(base, 1, 3, 24),
                             read_xforms(source, 1, 3, 24, base=False)], 1, 3, 24, trim=False)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [first.identifier]
        stage = Usd.Stage.Open(base.GetRootLayer(), session)
        second = merge_layer([read_xforms(stage, 1, 3, 24),
                              read_xforms(extra, 1, 3, 24, base=False)], 1, 3, 24, trim=False)
        session.subLayerPaths = [second.identifier, first.identifier]
        result = Usd.Stage.Open(base.GetRootLayer(), session)
        prim = result.GetPrimAtPath('/P')
        self.assertIn('xformOp:orient:mmv2FinalPose_2', prim.GetAttribute('xformOpOrder').Get())
        for frame in (1.5, 2.5):
            actual = np.asarray(UsdGeom.Xformable(prim).GetLocalTransformation(frame))
            expected = np.asarray(Gf.Matrix4d(1).SetRotate(
                Gf.Rotation(Gf.Vec3d(0, 0, 1), 60 * (frame - 1))))
            np.testing.assert_allclose(actual[:3, :3], expected[:3, :3], atol=1e-12)
            np.testing.assert_allclose(np.linalg.norm(actual[:3, :3], axis=1), 1, atol=1e-12)

    def test_shortest_arc_and_stretch(self):
        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTransformOp()
        stretch_a = np.array([[2., .2, 0.], [.2, 1., 0.], [0., 0., 1.]])
        stretch_b = np.array([[3., .4, 0.], [.4, 2., 0.], [0., 0., 1.]])
        for time, angle, stretch in ((1, 170, stretch_a), (2, -170, stretch_b)):
            matrix = np.asarray(Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), angle))).copy()
            matrix[:3, :3] = stretch @ matrix[:3, :3]
            matrix[3, 0] = time * 2
            op.Set(Gf.Matrix4d(*matrix.ravel()), time)
        result = np.asarray(sample_op(read_motion(stage, ['/P']), '/P', op.GetAttr().GetName(), [1.5])[0])
        rotation = np.asarray(Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), 180)))[:3, :3]
        np.testing.assert_allclose(result[:3, :3], (stretch_a + stretch_b) / 2 @ rotation, atol=1e-9)
        self.assertAlmostEqual(result[3, 0], 3)
