"""Characterize the current matrix-op sampling difference between nodes."""
import unittest

import hou
import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom
from motion_mixer_v2.retime import Row, retime_layer
from motion_mixer_v2.final_pose import read_xforms, merge_layer


class MatrixConsistencyTest(unittest.TestCase):
    def setUp(self):
        self.old_fps = hou.fps()
        self.addCleanup(hou.setFps, self.old_fps)
        hou.setFps(24)
        self.network = hou.node('/stage').createNode('subnet', 'matrix_consistency')
        self.addCleanup(self.network.destroy)
        base = self.network.createNode('pythonscript', 'base')
        base.parm('python').set("from pxr import UsdGeom\nUsdGeom.Xform.Define(hou.pwd().editableStage(), '/P')\n")
        source = self.network.createNode('pythonscript', 'animation')
        self.source = source
        source.parm('python').set('''from pxr import Gf, Sdf, Usd, UsdGeom
from motion_mixer_v2.retime import Row, retime_layer
from motion_mixer_v2.final_pose import read_xforms, merge_layer
op = UsdGeom.Xform.Define(hou.pwd().editableStage(), '/P').AddTransformOp()
for t, angle in ((1, 0), (5, 80), (9, 160)):
    m = Gf.Matrix4d(1).SetScale(.01) * Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), angle))
    m.SetTranslateOnly(Gf.Vec3d(t - 1, 0, 0)); op.Set(m, t)
''')
        config = self.network.createNode('configurelayer', 'rate')
        config.setInput(0, source)
        config.parm('timepersecond').deleteAllKeyframes()
        config.setParms({'settimepersecond': 1, 'timepersecond': 24})
        self.retime = self.network.createNode('mmv2_motion_retime', 'retime')
        self.retime.setInput(0, config)
        self.retime.parm('rows').set(1)
        self.retime.setParms({'target1': '/P', 'start1': 1, 'duration1': 8})
        base_config = self.network.createNode('configurelayer', 'base_rate')
        base_config.setInput(0, base)
        base_config.parm('timepersecond').deleteAllKeyframes()
        base_config.setParms({'settimepersecond': 1, 'timepersecond': 24})
        self.merge = self.network.createNode('mm_stage_merge', 'merge')
        self.merge.setInput(0, base_config); self.merge.setInput(1, config)
        for node in (self.retime, self.merge):
            node.parm('outputrangemode').set(1); node.parmTuple('outputrange').set((1, 9))

    @staticmethod
    def expected(frame):
        matrix = Gf.Matrix4d(1).SetScale(.01) * Gf.Matrix4d(1).SetRotate(
            Gf.Rotation(Gf.Vec3d(0, 0, 1), (frame - 1) * 20))
        matrix.SetTranslateOnly(Gf.Vec3d(frame - 1, 0, 0))
        return np.asarray(matrix)

    def test_identity_retime_uses_rigid_interpolation(self):
        stage = self.retime.stage()
        self.assertFalse(self.retime.errors())
        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/P'))
        for frame in range(1, 10):
            np.testing.assert_allclose(xf.GetLocalTransformation(frame), self.expected(frame), atol=1e-12, rtol=0)

    def test_nodes_dense_30fps(self):
        hou.setFps(30)
        self.source.parm('python').set('''from pxr import Gf, UsdGeom
op = UsdGeom.Xform.Define(hou.pwd().editableStage(), '/P').AddTransformOp()
for frame in range(1, 10):
    m = Gf.Matrix4d(1).SetScale(.01) * Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 0, 1), (frame - 1) * 20))
    m.SetTranslateOnly(Gf.Vec3d(frame - 1, 0, 0)); op.Set(m, frame * 24 / 30)
''')
        for node in (self.retime, self.merge):
            stage = node.stage()
            self.assertFalse(node.errors())
            self.assertEqual(stage.GetTimeCodesPerSecond(), 24)
            xf = UsdGeom.Xformable(stage.GetPrimAtPath('/P'))
            for frame in range(1, 10):
                np.testing.assert_allclose(xf.GetLocalTransformation(frame * 24 / 30),
                                           self.expected(frame), atol=1e-12, rtol=0)

    @staticmethod
    def dense_30fps():
        source, base = Usd.Stage.CreateInMemory(), Usd.Stage.CreateInMemory()
        for stage in (source, base):
            stage.SetTimeCodesPerSecond(24)
        UsdGeom.Xform.Define(base, '/P')
        op = UsdGeom.Xform.Define(source, '/P').AddTransformOp()
        for frame in range(1, 10):
            op.Set(Gf.Matrix4d(*MatrixConsistencyTest.expected(frame).ravel()), frame * 24 / 30)
        return source, base

    def test_identity_retime_dense_30fps(self):
        source, _ = self.dense_30fps()
        patch = retime_layer(source, [Row(('/P',), 1, 8)], 1, 9, 30, trim=False)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        output = Usd.Stage.Open(source.GetRootLayer(), session)
        xf = UsdGeom.Xformable(output.GetPrimAtPath('/P'))
        for frame in range(1, 10):
            np.testing.assert_allclose(xf.GetLocalTransformation(frame * 24 / 30),
                                       self.expected(frame), atol=1e-12, rtol=0)

    def test_merge_dense_30fps(self):
        source, base = self.dense_30fps()
        patch = merge_layer([read_xforms(base, 1, 9, 30),
                             read_xforms(source, 1, 9, 30, base=False)], 1, 9, 30, trim=False)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        output = Usd.Stage.Open(base.GetRootLayer(), session)
        xf = UsdGeom.Xformable(output.GetPrimAtPath('/P'))
        for frame in range(1, 10):
            np.testing.assert_allclose(xf.GetLocalTransformation(frame * 24 / 30),
                                       self.expected(frame), atol=1e-12, rtol=0)
        for frame in np.arange(1.5, 9, 1):
            actual = np.asarray(xf.GetLocalTransformation(frame * 24 / 30))
            np.testing.assert_allclose(actual, self.expected(frame), atol=1e-12, rtol=0)
            np.testing.assert_allclose(np.linalg.norm(actual[:3, :3], axis=1), .01, atol=1e-12, rtol=0)

    def test_merge_sparse_input_cooks(self):
        stage = self.merge.stage()
        self.assertFalse(self.merge.errors())
        self.assertTrue(stage.GetPrimAtPath('/P'))

    def test_merge_uses_same_interpolation(self):
        # Step 1 unifies op sampling.
        stage = self.merge.stage()
        self.assertFalse(self.merge.errors())
        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/P'))
        for frame in range(1, 10):
            np.testing.assert_allclose(xf.GetLocalTransformation(frame), self.expected(frame), atol=1e-12, rtol=0)

    def test_merge_half_frames_keep_axis_lengths(self):
        stage = self.merge.stage()
        self.assertFalse(self.merge.errors())
        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/P'))
        for frame in (1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5, 8.5):
            actual = np.asarray(xf.GetLocalTransformation(frame))
            np.testing.assert_allclose(actual, self.expected(frame), atol=1e-12, rtol=0)
            np.testing.assert_allclose(np.linalg.norm(actual[:3, :3], axis=1),
                                       [.01, .01, .01], atol=1e-9, rtol=0)
