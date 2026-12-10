import unittest

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

from motion_mixer_v2.motion import detach, local_matrix, read_motion, sample_op


class MotionSnapshotTest(unittest.TestCase):
    def test_resolved_authored_values_match_usd(self):
        layer = Sdf.Layer.CreateAnonymous('samples.usda')
        source = Usd.Stage.Open(layer)
        xf = UsdGeom.Xform.Define(source, '/Source')
        translate = xf.AddTranslateOp()
        translate.Set((1, 2, 3), 1)
        translate.Set((4, 5, 6), 3)
        rotate = xf.AddRotateXOp()
        rotate.Set(10, 1)
        rotate.GetAttr().Set(Sdf.ValueBlock(), 2)
        rotate.Set(30, 3)
        root = Sdf.Layer.CreateAnonymous('root.usda')
        root.subLayerPaths.append(layer.identifier)
        root.subLayerOffsets[0] = Sdf.LayerOffset(7, 2)
        stage = Usd.Stage.Open(root)
        target = stage.DefinePrim('/Reference', 'Xform')
        target.GetReferences().AddReference(layer.identifier, '/Source', Sdf.LayerOffset(4, 3))
        snapshot = read_motion(stage, ['/Source', '/Reference'])
        for path in ('/Source', '/Reference'):
            for attr in snapshot.prims[path].attributes.values():
                usd_attr = stage.GetPrimAtPath(path).GetAttribute(attr.name)
                expected = [usd_attr.Get(t) for t in attr.times]
                self.assertEqual(attr.values, tuple(expected))
                self.assertEqual([type(v) for v in attr.values], [type(v) for v in expected])
                self.assertEqual(attr.default, usd_attr.Get())
        self.assertEqual(snapshot.prims['/Source'].attributes[translate.GetAttr().GetName()].times, (9, 13))
        self.assertEqual(snapshot.prims['/Reference'].attributes[translate.GetAttr().GetName()].times, (7, 13))

    def test_digest_tracks_ancestor_order_block_and_rate(self):
        stage = Usd.Stage.CreateInMemory()
        parent = UsdGeom.Xform.Define(stage, '/Parent')
        translate = parent.AddTranslateXOp()
        translate.Set(0, 1)
        translate.Set(2, 3)
        parent.AddRotateZOp().Set(20)
        UsdGeom.Xform.Define(stage, '/Parent/Child')
        def digest():
            snapshot = read_motion(stage, ['/Parent/Child'])
            return snapshot.digest(['/Parent', '/Parent/Child'])
        first = digest()
        self.assertEqual(first, digest())
        parent.SetXformOpOrder(list(reversed(parent.GetOrderedXformOps())))
        second = digest()
        self.assertNotEqual(first, second)
        translate.GetAttr().Set(Sdf.ValueBlock(), 2)
        third = digest()
        self.assertNotEqual(second, third)
        stage.SetTimeCodesPerSecond(48)
        self.assertNotEqual(third, digest())

    def test_matrix_sampling_and_native_stack(self):
        stage = Usd.Stage.CreateInMemory()
        prim = UsdGeom.Xform.Define(stage, '/P')
        prim.AddTranslateOp().Set((1, 2, 3))
        prim.AddRotateXYZOp().Set((10, 20, 30))
        prim.AddTranslateOp(opSuffix='pivot').Set((2, 3, 4))
        prim.AddTranslateOp(opSuffix='pivot', isInverseOp=True)
        matrix = prim.AddTransformOp()
        matrix.Set(Gf.Matrix4d(1), 1)
        matrix.Set(Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(0, 1, 0), 80)), 9)
        snapshot = read_motion(stage, ['/P'])
        for time in (1, 9, 10):
            self.assertEqual(local_matrix(snapshot, '/P', time), prim.GetLocalTransformation(time))
        middle = sample_op(snapshot, '/P', matrix.GetAttr().GetName(), [5])[0]
        np.testing.assert_allclose(np.linalg.norm(np.asarray(middle)[:3, :3], axis=1), 1, atol=1e-12)
        stage.SetInterpolationType(Usd.InterpolationTypeHeld)
        held = read_motion(stage, ['/P'])
        self.assertEqual(local_matrix(held, '/P', 5), prim.GetLocalTransformation(5))

    def test_detached_sampling_survives_source_edit(self):
        stage = Usd.Stage.CreateInMemory()
        prim = UsdGeom.Xform.Define(stage, '/Parent/Child')
        translate = prim.AddTranslateXOp()
        translate.Set(1, 1)
        translate.Set(5, 5)
        snapshot = read_motion(stage, (), all_xformables=True)
        translate.Set(99, 5)
        copy = detach(snapshot)
        self.assertEqual(sample_op(copy, '/Parent/Child', 'xformOp:translateX', (3,)), [3])
        self.assertEqual(local_matrix(copy, '/Parent/Child', 3).ExtractTranslation()[0], 3)

    def test_values_and_settings_cannot_mutate_snapshot(self):
        stage = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(stage, '/P').AddTransformOp()
        op.Set(Gf.Matrix4d(1))
        op.Set(Gf.Matrix4d(1), 1)
        op.Set(Gf.Matrix4d(1).SetTranslate((1, 0, 0)), 2)
        stage.SetPopulationMask(Usd.StagePopulationMask([Sdf.Path('/P')]))
        snapshot = read_motion(stage, ['/P'])
        before = snapshot.digest(['/P'])
        attr = snapshot.prims['/P'].attributes[op.GetAttr().GetName()]
        attr.values[0].SetTranslateOnly((7, 0, 0))
        attr.default.SetTranslateOnly((8, 0, 0))
        sample_op(snapshot, '/P', attr.name, (1,))[0].SetTranslateOnly((9, 0, 0))
        snapshot.settings[2].Add(Sdf.Path('/Other'))
        self.assertEqual(snapshot.digest(['/P']), before)
        self.assertEqual(sample_op(snapshot, '/P', attr.name, (1,))[0], Gf.Matrix4d(1))

    def test_unrelated_clip_does_not_disable_cache(self):
        stage = Usd.Stage.CreateInMemory()
        UsdGeom.Xform.Define(stage, '/P')
        scope = stage.DefinePrim('/Unrelated', 'Scope')
        Usd.ClipsAPI(scope).SetClipAssetPaths([Sdf.AssetPath('missing.usd')])
        self.assertTrue(read_motion(stage, (), all_xformables=True).cacheable)
        UsdGeom.Xform.Define(stage, '/Unrelated/Child')
        self.assertFalse(read_motion(stage, (), all_xformables=True).cacheable)

    def test_session_opinions_disable_cache(self):
        stage = Usd.Stage.CreateInMemory()
        UsdGeom.Xform.Define(stage, '/P')
        stage.SetEditTarget(stage.GetSessionLayer())
        UsdGeom.Xformable(stage.GetPrimAtPath('/P')).AddTranslateXOp().Set(2)
        self.assertFalse(read_motion(stage, ['/P']).cacheable)
