import tempfile
import shutil
from pathlib import Path
import json
import unittest

import hou
import numpy as np
from pxr import Usd, UsdGeom

from motion_mixer_v2.retime import Row, progress


class DrawerDurationAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Path(tempfile.mkdtemp(prefix='mmv2-acc03-'))
        cls.addClassCleanup(shutil.rmtree, cls.directory)
        cls.directory.mkdir(parents=True, exist_ok=True)
        fixture = cls.directory / 'drawer.usda'
        cls.source = Usd.Stage.CreateNew(str(fixture))
        cls.source.SetTimeCodesPerSecond(24)
        drawer = UsdGeom.Xform.Define(cls.source, '/Cabinet/Drawer')
        translate = drawer.AddTranslateOp()
        for frame in range(1, 22):
            translate.Set(((frame - 1) / 2, 1, 0), frame)
        curved = UsdGeom.Xform.Define(cls.source, '/Cabinet/CurvedDrawer').AddTranslateOp()
        for k in range(113):
            u = k / 112
            curved.Set((10 * u**2, 1 + 2 * u**3, -3 * u**2), 1 + 20 * u)
        cls.source.GetRootLayer().Save()
        hou.setFps(24)
        cls.network = hou.node('/stage').createNode('subnet', 'acc03_drawer')
        input_node = cls.network.createNode('sublayer')
        input_node.parm('filepath1').set(str(fixture))
        cls.node = cls.network.createNode('mmv2_motion_retime')
        cls.node.setInput(0, input_node)
        cls.node.parm('rows').set(1)
        cls.node.parm('target1').set('/Cabinet/Drawer')
        cls.node.parm('start1').set(49)
        cls.node.parm('duration1').set(20)
        cls.node.parm('outputrangemode').set(1)
        cls.node.parmTuple('outputrange').deleteAllKeyframes()
        cls.node.parmTuple('outputrange').set((0, 100))

    @classmethod
    def tearDownClass(cls):
        cls.network.destroy()

    def test_duration_twenty_to_thirty_and_zero_velocity_clock(self):
        self.node.parm('duration1').set(20)
        self.node.parm('easein1').set(0)
        self.node.parm('easeout1').set(0)
        baseline = self.node.stage()
        self.assertEqual(self.node.errors(), ())
        before = Usd.Stage.Open(baseline.Flatten())
        self.assertEqual(before.GetPrimAtPath('/Cabinet/Drawer').GetAttribute('xformOp:translate').Get(69),
                         self.source.GetPrimAtPath('/Cabinet/Drawer').GetAttribute('xformOp:translate').Get(21))
        self.node.parm('duration1').set(30)
        self.node.parm('easein1').set(5)
        self.node.parm('easeout1').set(5)
        cooked = self.node.stage()
        self.assertIsNotNone(cooked)
        self.assertEqual(self.node.errors(), ())
        output = Usd.Stage.Open(cooked.Flatten())
        attr = output.GetPrimAtPath('/Cabinet/Drawer').GetAttribute('xformOp:translate')
        self.assertEqual(attr.GetTimeSamples(), list(range(49, 80)))
        expected = {49: 0, 50: .04, 51: .16, 54: 1, 59: 3, 64: 5,
                    69: 7, 74: 9, 77: 9.84, 78: 9.96, 79: 10}
        for frame, x in expected.items():
            self.assertAlmostEqual(attr.Get(frame)[0], x, places=12)
        self.assertLess(attr.Get(78)[0], 10)
        self.assertEqual(attr.Get(79), self.source.GetPrimAtPath('/Cabinet/Drawer').GetAttribute('xformOp:translate').Get(21))
        self.assertEqual(attr.Get(48), attr.Get(49))
        self.assertEqual(attr.Get(80), attr.Get(79))
        samples = np.asarray([attr.Get(f)[0] for f in range(49, 80)])
        self.assertTrue(np.all(np.diff(samples) >= 0))
        np.testing.assert_allclose(np.diff(samples[5:26]), .4, atol=1e-12, rtol=0)
        fitted_velocity = [(-3 * samples[0] + 4 * samples[1] - samples[2]) / 2,
                           (3 * samples[-1] - 4 * samples[-2] + samples[-3]) / 2]
        np.testing.assert_allclose(fitted_velocity, 0, atol=1e-12, rtol=0)
        row = Row(('/Cabinet/Drawer',), 49, 30, 5, 5)
        clock_probes = []
        for epsilon in (.01, .001, .0001):
            velocities = [10 * (progress(49 + epsilon, row) - progress(49, row)) / epsilon,
                          10 * (progress(79, row) - progress(79 - epsilon, row)) / epsilon]
            clock_probes.append({'epsilon_frames': epsilon, 'velocities': velocities})
        self.assertLess(max(abs(v) for v in clock_probes[-1]['velocities']), 1e-5)
        self.assertLess(max(abs(v) for v in clock_probes[-1]['velocities']),
                        max(abs(v) for v in clock_probes[0]['velocities']) / 90)
        epsilon = .0001
        usd_velocity = [(attr.Get(49 + epsilon)[0] - attr.Get(49)[0]) / epsilon,
                        (attr.Get(79)[0] - attr.Get(79 - epsilon)[0]) / epsilon]
        result = {'acceptance': 3, 'fixture': str(self.directory / 'drawer.usda'),
                  'duration_before': 20, 'duration_after': 30, 'ease_in_out': [5, 5],
                  'start': 49, 'old_end': 69, 'new_end': 79,
                  'integer_positions': {str(f): attr.Get(f)[0] for f in expected},
                  'endpoint_pose_error': 0, 'quadratic_fit_endpoint_velocities': fitted_velocity,
                  'clock_endpoint_secants': clock_probes, 'usd_interpolation': str(output.GetInterpolationType()),
                  'usd_endpoint_secants': usd_velocity, 'velocity_unit': 'source length units per frame',
                  'integer_frames_and_clock_passed': True,
                  'decision': '用户决定 2026-11-02',
                  'criterion': 'Clock and duration diagnostics only; whole-frame acceptance is written by the whole-frame test.',
                  'subframe_diagnostic': 'Linear USD interpolation has nonzero one-sided endpoint velocity; subframe derivatives are outside the decided acceptance criterion.'}
        (self.directory / 'clock-result.json').write_text(json.dumps(result, indent=2) + '\n')

    def test_zero_endpoint_velocity_from_whole_frame_positions(self):
        result_path = self.directory / 'result.json'
        result_path.unlink(missing_ok=True)
        self.node.parm('duration1').set(30)
        self.node.parm('easein1').set(2)
        self.node.parm('easeout1').set(2)
        self.addCleanup(self.node.parm('target1').set, '/Cabinet/Drawer')
        u = np.array([0, 1, *range(4, 109, 4), 111, 112]) / 112
        cases = []
        for path, expected in (
                ('/Cabinet/Drawer', np.column_stack((10 * u, np.ones(31), np.zeros(31)))),
                ('/Cabinet/CurvedDrawer', np.column_stack((10 * u**2, 1 + 2 * u**3, -3 * u**2)))):
            with self.subTest(path=path):
                self.node.parm('target1').set(path)
                output = self.node.stage()
                self.assertIsNotNone(output)
                self.assertEqual(self.node.errors(), ())
                attr = output.GetPrimAtPath(path).GetAttribute('xformOp:translate')
                self.assertEqual(attr.GetTimeSamples(), list(range(49, 80)))
                positions = np.array([attr.Get(frame) for frame in range(49, 80)])
                np.testing.assert_allclose(positions, expected, atol=1e-12, rtol=0)
                velocities = [(-3 * positions[0] + 4 * positions[1] - positions[2]) / 2,
                              (3 * positions[-1] - 4 * positions[-2] + positions[-3]) / 2]
                if path == '/Cabinet/Drawer':
                    np.testing.assert_allclose(velocities, 0, atol=1e-12, rtol=0)
                else:
                    expected_velocities = [(-3 * expected[0] + 4 * expected[1] - expected[2]) / 2,
                                           (3 * expected[-1] - 4 * expected[-2] + expected[-3]) / 2]
                    np.testing.assert_allclose(velocities, expected_velocities, atol=1e-12, rtol=0)
                    np.testing.assert_allclose(np.array(velocities)[:, 0],
                                               [-15 / 3136, 15 / 3136], atol=1e-12, rtol=0)
                np.testing.assert_array_equal(attr.Get(79),
                                              self.source.GetPrimAtPath(path).GetAttribute('xformOp:translate').Get(21))
                cases.append({'path': path, 'endpoint_velocities': np.asarray(velocities).tolist(),
                              'action_frames_checked': len(positions), 'endpoint_pose_error': 0})
        if len(cases) == 2:
            result = {'acceptance': 3, 'acceptance_passed': True,
                      'decision': '用户决定 2026-11-02', 'ease_in_out': [2, 2],
                      'criterion': 'Linear fixture endpoint stencil <=1e-12 units/frame; nonlinear fixture matches independent positions and nonzero stencil.',
                      'cases': cases}
            result_path.write_text(json.dumps(result, indent=2) + '\n')


if __name__ == '__main__':
    unittest.main()
