import unittest

from pxr import Sdf, Usd, UsdGeom

from motion_mixer_v2.retime import Row, retime_layer


class StaggerTest(unittest.TestCase):
    def test_only_topmost_xform_targets_advance_stagger(self):
        stage = Usd.Stage.CreateInMemory()
        UsdGeom.Xform.Define(stage, '/Product').AddTranslateOp().Set((1, 0, 0))
        UsdGeom.Xform.Define(stage, '/Product/Static').AddRotateZOp().Set(30.)
        for index in range(8):
            path = f'/Product/Screw{index}'
            for target in (path, path + '/AnimatedChild'):
                rotate = UsdGeom.Xform.Define(stage, target).AddRotateZOp()
                for frame in range(1, 26):
                    rotate.Set((frame - 1) * 45., frame)
            UsdGeom.Mesh.Define(stage, path + '/Mesh')
            UsdGeom.Scope.Define(stage, path + '/Mesh/Scope')
        paths = tuple(str(prim.GetPath()) for prim in stage.Traverse())
        row = Row(tuple(reversed(paths)), 49, 24, stagger=3)
        patch = retime_layer(stage, [row], 0, 100, 24)
        session = Sdf.Layer.CreateAnonymous()
        session.subLayerPaths = [patch.identifier]
        output = Usd.Stage.Open(stage.GetRootLayer(), session)
        for index in range(8):
            start = 49 + index * 3
            for path in (f'/Product/Screw{index}', f'/Product/Screw{index}/AnimatedChild'):
                with self.subTest(path=path):
                    attr = output.GetPrimAtPath(path).GetAttribute('xformOp:rotateZ')
                    self.assertEqual(attr.Get(start), 0.)
                    self.assertEqual(attr.Get(start + 1), 45.)
                    self.assertEqual(attr.Get(start + 24), 1080.)


if __name__ == '__main__':
    unittest.main()
