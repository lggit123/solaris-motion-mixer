import tempfile
import shutil
from pathlib import Path
import json
import unittest

import hou
import numpy as np
from pxr import Usd, UsdGeom


class ReversedDoorAcceptanceTest(unittest.TestCase):
    def test_reversed_door_holds_assembled_pose_before_start(self):
        directory = Path(tempfile.mkdtemp(prefix='mmv2-acc04-'))
        self.addCleanup(shutil.rmtree, directory)
        directory.mkdir(parents=True, exist_ok=True)
        fixture = directory / 'door.usda'
        source = Usd.Stage.CreateNew(str(fixture))
        source.SetTimeCodesPerSecond(24)
        cabinet = UsdGeom.Xform.Define(source, '/Cabinet')
        cabinet.AddRotateZOp().Set(30)
        door = UsdGeom.Xform.Define(source, '/Cabinet/Door')
        door.AddTranslateOp().Set((2, 3, 0))
        door.AddTranslateOp(opSuffix='pivot').Set((-.5, 0, 0))
        rotate = door.AddRotateZOp()
        for frame in range(1, 26):
            rotate.Set(90 - (frame - 1) * 3.75, frame)
        door.AddTranslateOp(opSuffix='pivot', isInverseOp=True)
        source.GetRootLayer().Save()
        hou.setFps(24)
        network = hou.node('/stage').createNode('subnet', 'acc04_door')
        try:
            input_node = network.createNode('sublayer')
            input_node.parm('filepath1').set(str(fixture))
            node = network.createNode('mmv2_motion_retime')
            node.setInput(0, input_node)
            node.parm('rows').set(1)
            node.parm('target1').set('/Cabinet/Door')
            node.parm('start1').set(49)
            node.parm('duration1').set(24)
            node.parm('reverse1').set(True)
            node.parm('prehold1').set(True)
            node.parm('posthold1').set(True)
            node.parm('outputrangemode').set(1)
            node.parmTuple('outputrange').deleteAllKeyframes()
            node.parmTuple('outputrange').set((0, 100))
            cooked = node.stage()
            self.assertIsNotNone(cooked)
            self.assertEqual(node.errors(), ())
            output = Usd.Stage.Open(cooked.Flatten())
            actual = UsdGeom.Xformable(output.GetPrimAtPath('/Cabinet/Door'))
            self.assertEqual(actual.GetXformOpOrderAttr().Get(), door.GetXformOpOrderAttr().Get())
            angles = output.GetPrimAtPath('/Cabinet/Door').GetAttribute('xformOp:rotateZ')
            self.assertEqual(angles.GetTimeSamples(), list(range(49, 74)))
            pre_errors, action_errors, post_errors = [], [], []
            for frame in range(101):
                source_time = 25 if frame < 49 else max(1, 25 - (frame - 49))
                expected = np.asarray(door.ComputeLocalToWorldTransform(source_time))
                value = np.asarray(actual.ComputeLocalToWorldTransform(frame))
                error = float(np.max(np.abs(value - expected)))
                self.assertLessEqual(error, 1e-12, frame)
                (pre_errors if frame < 49 else action_errors if frame <= 73 else post_errors).append(error)
            self.assertEqual(angles.Get(0), 0)
            self.assertEqual(angles.Get(48), 0)
            self.assertEqual(angles.Get(49), 0)
            self.assertEqual(angles.Get(50), 3.75)
            self.assertEqual(angles.Get(73), 90)
            result = {'acceptance': 4, 'fixture': str(fixture),
                      'source_range': [1, 25], 'source_door_angles': [90, 0],
                      'assembled_source_frame': 25, 'start': 49, 'end': 73,
                      'prehold_frames_checked': 49, 'action_frames_checked': 25,
                      'posthold_frames_checked': 27, 'world_matrices_checked': 101,
                      'prehold_max_world_error': max(pre_errors),
                      'action_max_world_error': max(action_errors),
                      'posthold_max_world_error': max(post_errors),
                      'output_angles': {str(f): angles.Get(f) for f in (0, 48, 49, 50, 73, 100)},
                      'op_order_preserved': True, 'errors': 0, 'passed': True}
            (directory / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        finally:
            network.destroy()


if __name__ == '__main__':
    unittest.main()
