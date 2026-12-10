import tempfile
import shutil
from pathlib import Path
import json
import unittest

import hou
import numpy as np
from pxr import Usd, UsdGeom


class ScrewStaggerAcceptanceTest(unittest.TestCase):
    def test_eight_screws_stagger_three_and_keep_original_turns(self):
        directory = Path(tempfile.mkdtemp(prefix='mmv2-acc02-'))
        self.addCleanup(shutil.rmtree, directory)
        directory.mkdir(parents=True, exist_ok=True)
        fixture = directory / 'screws.usda'
        source = Usd.Stage.CreateNew(str(fixture))
        source.SetTimeCodesPerSecond(24)
        paths = tuple(f'/Cabinet/Screw{i}' for i in (7, 2, 5, 0, 6, 1, 4, 3))
        for index, path in enumerate(paths):
            screw = UsdGeom.Xform.Define(source, path)
            screw.AddTranslateOp().Set((index * 2, 1, 0))
            rotate = screw.AddRotateZOp()
            for frame in range(1, 26):
                rotate.Set(index * 10 + (frame - 1) * (index + 3) * 15, frame)
        source.GetRootLayer().Save()
        hou.setFps(24)
        network = hou.node('/stage').createNode('subnet', 'acc02_screws')
        try:
            input_node = network.createNode('sublayer')
            input_node.parm('filepath1').set(str(fixture))
            node = network.createNode('mmv2_motion_retime')
            node.setInput(0, input_node)
            node.parm('rows').set(1)
            node.parm('target1').set(' '.join(reversed(paths)))
            node.parm('start1').set(49)
            node.parm('duration1').set(24)
            node.parm('stagger1').set(3)
            node.parm('prehold1').set(True)
            node.parm('posthold1').set(True)
            node.parm('outputrangemode').set(1)
            node.parmTuple('outputrange').deleteAllKeyframes()
            node.parmTuple('outputrange').set((0, 100))
            cooked = node.stage()
            self.assertIsNotNone(cooked)
            self.assertEqual(node.errors(), ())
            output = Usd.Stage.Open(cooked.Flatten())
            measurements = []
            for index, path in enumerate(paths):
                with self.subTest(path=path):
                    original = source.GetPrimAtPath(path).GetAttribute('xformOp:rotateZ')
                    actual = output.GetPrimAtPath(path).GetAttribute('xformOp:rotateZ')
                    start = 49 + index * 3
                    self.assertEqual(actual.GetTimeSamples(), list(range(start, start + 25)))
                    values = np.asarray([actual.Get(f) for f in range(101)])
                    angles = original.Get(1) + np.clip((np.arange(101) - start) / 24, 0, 1) * (
                        original.Get(25) - original.Get(1))
                    error = float(np.max(np.abs(values - angles)))
                    self.assertLessEqual(error, 1e-10)
                    self.assertEqual(actual.Get(start), original.Get(1))
                    self.assertEqual(actual.Get(start + 24), original.Get(25))
                    first_change = int(np.flatnonzero(values != original.Get(1))[0])
                    self.assertEqual(first_change, start + 1)
                    turns = (actual.Get(start + 24) - actual.Get(start)) / 360
                    self.assertEqual(turns, index + 3)
                    measurements.append({'path': path, 'start': start, 'end': start + 24,
                                         'first_changed_sample': first_change,
                                         'source_turns': (original.Get(25) - original.Get(1)) / 360,
                                         'output_turns': turns, 'angle_max_error_degrees': error})
            result = {'acceptance': 2, 'fixture': str(fixture), 'houdini': hou.applicationVersionString(),
                      'screws': measurements, 'stagger': 3, 'samples_checked': 808,
                      'errors': 0, 'passed': True}
            (directory / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        finally:
            network.destroy()


if __name__ == '__main__':
    unittest.main()
