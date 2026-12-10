import re
import unittest
import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom
from motion_mixer_v2.retime import Row, retime_layer
from motion_mixer_v2.strings import tr


class UsdAcceptanceTest(unittest.TestCase):
    def test_retime_rejects_inherited_shear_and_respects_reset_stack(self):
        for animated_child in (True, False):
            with self.subTest(animated_child=animated_child):
                source = Usd.Stage.CreateInMemory()
                good = UsdGeom.Xform.Define(source, '/Good').AddRotateZOp()
                good.Set(0., 1)
                good.Set(90., 3)
                parent = UsdGeom.Xform.Define(source, '/P')
                scale = parent.AddScaleOp()
                child = UsdGeom.Xform.Define(source, '/P/C')
                rotate = child.AddRotateZOp()
                if animated_child:
                    scale.Set(Gf.Vec3f(2, 1, 1))
                    rotate.Set(0., 1)
                    rotate.Set(90., 3)
                else:
                    scale.Set(Gf.Vec3f(1, 1, 1), 1)
                    scale.Set(Gf.Vec3f(2, 1, 1), 3)
                    rotate.Set(45.)
                before = source.GetRootLayer().ExportToString()
                row = Row(('/Good', '/P/C'), 1, 2)
                with self.assertRaisesRegex(ValueError, '^' + re.escape(tr('sheared_matrix', path='/P/C')) + '$'):
                    retime_layer(source, [row], 1, 3, 24)
                self.assertEqual(source.GetRootLayer().ExportToString(), before)
                child.SetResetXformStack(True)
                patch = retime_layer(source, [row], 1, 3, 24)
                self.assertIsNotNone(patch.GetAttributeAtPath('/Good.xformOp:rotateZ'))

    def test_retime_interpolates_source_matrix_rotation_without_shear(self):
        source = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(source, '/Interpolated').AddTransformOp()
        op.Set(Gf.Matrix4d(1), 1)
        op.Set(Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(1, 1, 0), 90)), 3)
        before = source.GetRootLayer().ExportToString()
        patch = retime_layer(source, [Row(('/Interpolated',), 1, 2)], 1, 3, 24)
        actual = patch.QueryTimeSample(op.GetAttr().GetPath(), 2)
        expected = Gf.Matrix4d(1).SetRotate(Gf.Rotation(Gf.Vec3d(1, 1, 0), 45))
        np.testing.assert_allclose(actual, expected, atol=1e-9)
        self.assertEqual(source.GetRootLayer().ExportToString(), before)

    def test_retime_checks_animated_ancestors_for_target_without_local_ops(self):
        source = Usd.Stage.CreateInMemory()
        UsdGeom.Xform.Define(source, '/P').AddScaleOp().Set(Gf.Vec3f(2, 1, 1))
        rotate = UsdGeom.Xform.Define(source, '/P/R').AddRotateZOp()
        rotate.Set(0., 1)
        rotate.Set(90., 3)
        child = UsdGeom.Xform.Define(source, '/P/R/C')
        before = source.GetRootLayer().ExportToString()
        with self.assertRaisesRegex(ValueError, '^' + re.escape(tr('sheared_matrix', path='/P/R/C')) + '$'):
            retime_layer(source, [Row(('/P/R/C',), 1, 2)], 1, 3, 24)
        self.assertEqual(source.GetRootLayer().ExportToString(), before)
        child.SetResetXformStack(True)
        patch = retime_layer(source, [Row(('/P/R/C',), 1, 2)], 1, 3, 24)
        self.assertEqual(len(patch.rootPrims), 0)

    def test_retime_rejects_shear_without_publishing_partial_output(self):
        source = Usd.Stage.CreateInMemory()
        rotate = UsdGeom.Xform.Define(source, '/Good').AddRotateZOp()
        rotate.Set(0., 1)
        rotate.Set(90., 25)
        matrix = Gf.Matrix4d(1)
        matrix[0, 1] = .5
        op = UsdGeom.Xform.Define(source, '/Sheared').AddTransformOp()
        for time in (Usd.TimeCode.Default(), Usd.TimeCode(1)):
            with self.subTest(time=time):
                op.GetAttr().Clear()
                op.Set(matrix, time)
                before = source.GetRootLayer().ExportToString()
                with self.assertRaisesRegex(ValueError, '^' + re.escape(tr('sheared_matrix', path='/Sheared')) + '$'):
                    retime_layer(source, [Row(('/Good', '/Sheared'), 49, 24)], 0, 80, 24)
                self.assertEqual(source.GetRootLayer().ExportToString(), before)

    def test_passthrough_before_and_after_clip(self):
        source = Usd.Stage.CreateInMemory()
        rotate = UsdGeom.Xform.Define(source, '/P').AddRotateZOp()
        rotate.Set(-450., -10)
        rotate.Set(1800., 40)
        other = UsdGeom.Xform.Define(source, '/Unselected').AddTranslateOp()
        other.Set(Gf.Vec3d(1, 2, 3), 0)
        other.Set(Gf.Vec3d(4, 5, 6), 40)
        patch = retime_layer(source, [Row(('/P',), 10, 10, pre_hold=False, post_hold=False)], 0, 30, 24)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        output = Usd.Stage.Open(source.GetRootLayer(), session)
        result = output.GetAttributeAtPath('/P.xformOp:rotateZ')
        for frame in (0, 5, 9, 21, 25, 30):
            self.assertEqual(result.Get(frame), rotate.Get(frame), frame)
        for frame, value in ((10, -450.), (15, 675.), (20, 1800.)):
            self.assertEqual(result.Get(frame), value, frame)
        self.assertIsNone(patch.GetPrimAtPath('/Unselected'))
        self.assertEqual(output.GetAttributeAtPath('/Unselected.xformOp:translate').GetTimeSamples(), [0., 40.])

    def test_reverse_hold_before_reads_assembled_last_pose(self):
        source = Usd.Stage.CreateInMemory()
        rotate = UsdGeom.Xform.Define(source, '/Door').AddRotateYOp()
        rotate.Set(0., 1)
        rotate.Set(90., 25)
        patch = retime_layer(source, [Row(('/Door',), 49, 24, reverse=True)], 0, 80, 24)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        output = Usd.Stage.Open(source.GetRootLayer(), session)
        for frame in (0, 38, 48, 49):
            self.assertEqual(output.GetAttributeAtPath('/Door.xformOp:rotateY').Get(frame), 90.)
        self.assertEqual(patch.QueryTimeSample('/Door.xformOp:rotateY', 61), 45.)
        self.assertEqual(patch.QueryTimeSample('/Door.xformOp:rotateY', 73), 0.)

    def test_overlap_later_row_wins_and_source_is_unchanged(self):
        source = Usd.Stage.CreateInMemory()
        for path in ('/A', '/B', '/C'):
            op = UsdGeom.Xform.Define(source, path).AddTranslateXOp()
            op.Set(0., 1)
            op.Set(24., 25)
        before = source.GetRootLayer().ExportToString()
        rows = [Row(('/B', '/A'), 1, 24), Row(('/C', '/A', '/B'), 1, 24, reverse=True)]
        patch = retime_layer(source, rows, 1, 25, 24)
        for path in ('/A', '/B', '/C'):
            self.assertEqual(patch.QueryTimeSample(path + '.xformOp:translateX', 1), 24.)
            self.assertEqual(patch.QueryTimeSample(path + '.xformOp:translateX', 25), 0.)
        self.assertEqual(source.GetRootLayer().ExportToString(), before)

    def test_explicit_target_beats_pattern_in_either_row_order(self):
        source = Usd.Stage.CreateInMemory()
        for path in ('/P', '/P/C'):
            op = UsdGeom.Xform.Define(source, path).AddTranslateXOp()
            op.Set(0., 1)
            op.Set(24., 25)
        broad = Row(('/P', '/P/C'), 1, 24, explicit_paths=frozenset())
        explicit = Row(('/P/C',), 1, 24, reverse=True)
        for rows in ([broad, explicit], [explicit, broad]):
            with self.subTest(rows=rows):
                patch = retime_layer(source, rows, 1, 25, 24)
                self.assertEqual(patch.QueryTimeSample('/P.xformOp:translateX', 1), 0.)
                self.assertEqual(patch.QueryTimeSample('/P/C.xformOp:translateX', 1), 24.)
                self.assertEqual(patch.QueryTimeSample('/P.xformOp:translateX', 25), 24.)
                self.assertEqual(patch.QueryTimeSample('/P/C.xformOp:translateX', 25), 0.)

    def test_pattern_tie_uses_later_row(self):
        source = Usd.Stage.CreateInMemory()
        op = UsdGeom.Xform.Define(source, '/P').AddTranslateXOp()
        op.Set(0., 1)
        op.Set(24., 25)
        rows = [Row(('/P',), 1, 24, explicit_paths=frozenset()),
                Row(('/P',), 1, 24, reverse=True, explicit_paths=frozenset())]
        patch = retime_layer(source, rows, 1, 25, 24)
        self.assertEqual(patch.QueryTimeSample('/P.xformOp:translateX', 1), 24.)

    def test_overlap_keeps_original_row_clock_and_stagger_indices(self):
        source = Usd.Stage.CreateInMemory()
        for path, end in (('/A', 25), ('/B', 13)):
            op = UsdGeom.Xform.Define(source, path).AddTranslateXOp()
            op.Set(0., 1)
            op.Set(float(end - 1), end)
        rows = [Row(('/A', '/B'), 1, 24, stagger=3, explicit_paths=frozenset()),
                Row(('/A',), 1, 24, reverse=True)]
        patch = retime_layer(source, rows, 1, 28, 24)
        self.assertEqual(patch.QueryTimeSample('/B.xformOp:translateX', 4), 0.)
        self.assertEqual(patch.QueryTimeSample('/B.xformOp:translateX', 16), 12.)

    def test_zero_rows_returns_empty_patch_even_for_static_shear(self):
        source = Usd.Stage.CreateInMemory()
        matrix = Gf.Matrix4d(1)
        matrix[0, 1] = .5
        UsdGeom.Xform.Define(source, '/P').AddTransformOp().Set(matrix)
        before = source.GetRootLayer().ExportToString()
        patch = retime_layer(source, [], 1, 25, 24)
        self.assertFalse(patch.rootPrims)
        self.assertEqual(source.GetRootLayer().ExportToString(), before)

    def test_retime_multiturn_and_time_code_rate(self):
        source = Usd.Stage.CreateInMemory()
        source.SetTimeCodesPerSecond(48)
        screw = UsdGeom.Xform.Define(source, '/Screw')
        screw.SetResetXformStack(True)
        screw.AddTranslateOp(opSuffix='pivot').Set(Gf.Vec3d(1, 2, 3))
        rotate = screw.AddRotateZOp()
        screw.AddTranslateOp(opSuffix='pivot', isInverseOp=True)
        for frame in range(1, 26):
            rotate.Set((frame - 1) * 45., frame * 2)
        patch = retime_layer(source, [Row(('/Screw',), 49, 24)], 0, 80, 24)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        output = Usd.Stage.Open(source.GetRootLayer(), session)
        attr = output.GetAttributeAtPath('/Screw.xformOp:rotateZ')
        self.assertEqual(attr.Get(146), 1080.)
        for frame in range(49, 74):
            self.assertAlmostEqual(attr.Get(frame * 2), (frame - 49) * 45.)
        self.assertEqual(list(screw.GetXformOpOrderAttr().Get()),
                         list(UsdGeom.Xformable(output.GetPrimAtPath('/Screw')).GetXformOpOrderAttr().Get()))



if __name__ == '__main__':
    unittest.main()
