import unittest

import hou
from pxr import UsdGeom


class LiveBranchMergeTest(unittest.TestCase):
    def test_shared_upstream_preserves_host_motion_and_recooks(self):
        network = hou.node('/stage').createNode('subnet', 'live_branch_regression')
        self.addCleanup(network.destroy)
        self.addCleanup(hou.setFps, hou.fps())
        hou.setFps(24)
        source = network.createNode('pythonscript', 'shared_source')
        source.parm('python').set('''from pxr import Gf, UsdGeom
stage = hou.pwd().editableStage()
UsdGeom.Xform.Define(stage, '/Host').AddTranslateOp().Set(Gf.Vec3d(20, 0, 0))
UsdGeom.Xform.Define(stage, '/Host/Hardware').AddTranslateOp().Set(Gf.Vec3d(0, 1, 0))
''')
        floor = network.createNode('pythonscript', 'moving_host')
        floor.setInput(0, source)
        floor.addSpareParmTuple(hou.FloatParmTemplate('distance', 'Distance', 1,
                                                    default_value=(2,)))
        floor.parm('python').set('''from pxr import Gf
node = hou.pwd()
distance = node.evalParm('distance')
attr = node.editableStage().GetAttributeAtPath('/Host.xformOp:translate')
for frame in range(5):
    attr.Set(Gf.Vec3d(distance * frame, 0, 0), frame)
''')
        assembly = network.createNode('pythonscript', 'static_assembly')
        assembly.setInput(0, source)
        assembly.addSpareParmTuple(hou.FloatParmTemplate('travel', 'Travel', 1, default_value=(4,)))
        assembly.parm('python').set('''from pxr import Gf
node = hou.pwd()
attr = node.editableStage().GetAttributeAtPath('/Host/Hardware.xformOp:translate')
attr.Set(Gf.Vec3d(0, 1, 0), 2)
attr.Set(Gf.Vec3d(0, 1 + node.evalParm('travel'), 0), 4)
''')
        merge = network.createNode('mm_stage_merge')
        merge.setInput(0, floor)
        merge.setInput(1, assembly)
        merge.parm('outputrangemode').set(1)
        merge.parmTuple('outputrange').deleteAllKeyframes()
        merge.parmTuple('outputrange').set((0, 4))
        for distance, travel, expected_x, expected_y in (
                (2, 4, [0, 2, 4, 6, 8], [1, 1, 1, 3, 5]),
                (3, 4, [0, 3, 6, 9, 12], [1, 1, 1, 3, 5]),
                (3, 8, [0, 3, 6, 9, 12], [1, 1, 1, 5, 9])):
            floor.parm('distance').set(distance)
            assembly.parm('travel').set(travel)
            stage = merge.stage()
            self.assertIsNotNone(stage, merge.errors())
            self.assertFalse(merge.errors(), merge.errors())
            for frame in range(5):
                for path, ys in (('/Host', [0] * 5), ('/Host/Hardware', expected_y)):
                    with self.subTest(distance=distance, travel=travel, frame=frame, path=path):
                        xf = UsdGeom.Xformable(stage.GetPrimAtPath(path))
                        position = xf.ComputeLocalToWorldTransform(frame).ExtractTranslation()
                        self.assertAlmostEqual(position[0], expected_x[frame], places=12)
                        self.assertAlmostEqual(position[1], ys[frame], places=12)
                        self.assertAlmostEqual(position[2], 0, places=12)
