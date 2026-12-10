import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import hou
from pxr import UsdGeom
from motion_mixer_v2 import layers, lop, timeline_model


class CurvesTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'curve_test')
        self.addCleanup(self.network.destroy)
        self.addCleanup(hou.setFrame, hou.frame())
        self.addCleanup(hou.setFps, hou.fps())
        hou.setFps(24)
        self.source = self.network.createNode('pythonscript')
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/A', '/B'):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateXOp()
    op.Set(1., 1)
    op.Set(50., 50)
''')
        self.host = self.network.createNode('mmv2_motion_retime')
        self.host.setInput(0, self.source)
        self.host.parm('outputrangemode').set(1)
        self.host.parmTuple('outputrange').deleteAllKeyframes()
        self.host.parmTuple('outputrange').set((1, 50))

    def value(self, path, frame):
        stage = self.host.stage()
        self.assertIsNotNone(stage, self.host.errors())
        return UsdGeom.Xformable(stage.GetPrimAtPath(path)).GetLocalTransformation(frame)[3][0]

    def key(self, node, values):
        keys = []
        for frame, value in values:
            key = hou.Keyframe()
            key.setFrame(frame)
            key.setValue(value)
            key.setExpression('linear()', hou.exprLanguage.Hscript)
            keys.append(key)
        node.parm('mmv2frame').setKeyframes(keys)

    def test_identity_and_keyed_unrowed_and_bypass(self):
        timeline_model.add_row(self.host, paths=('/A',))
        expected = [self.value('/A', f) for f in range(1, 51)]
        before = self.host.stage().Flatten().ExportToString()
        curve = layers.add_curve(self.host, ('/A', '/B'))
        self.assertTrue(self.host.matchesCurrentDefinition())
        self.assertEqual(self.host.stage().Flatten().ExportToString(), before)
        self.key(curve, ((1, 1), (25, 25), (50, 50)))
        self.assertEqual(self.host.stage().Flatten().ExportToString(), before)
        self.assertEqual([self.value('/A', f) for f in range(1, 51)], expected)
        self.key(curve, ((1, 1), (30, 10), (40, 10), (50, 50)))
        self.assertEqual(self.value('/A', 35), expected[9])
        self.assertAlmostEqual(self.value('/B', 35), 10.)
        layers.toggle(curve)
        self.assertEqual(self.value('/A', 35), expected[34])
        hou.undos.performUndo()
        self.assertEqual(self.value('/A', 35), expected[9])
        hou.undos.performRedo()
        self.assertEqual(self.value('/A', 35), expected[34])

    def test_curve_feeds_animated_merge_input(self):
        base = self.network.createNode('pythonscript')
        base.parm('python').set('''from pxr import UsdGeom
UsdGeom.Xform.Define(hou.pwd().editableStage(), '/A').AddTranslateXOp().Set(100.)
''')
        curve = layers.add_curve(self.host, ('/A',))
        self.key(curve, ((1, 1), (30, 10), (40, 10), (50, 50)))
        merge = self.network.createNode('mm_stage_merge')
        merge.setInput(0, base)
        merge.setInput(1, self.host)
        merge.parm('outputrangemode').set(1)
        merge.parmTuple('outputrange').deleteAllKeyframes()
        merge.parmTuple('outputrange').set((1, 50))
        stage = merge.stage()
        self.assertIsNotNone(stage, merge.errors())
        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/A'))
        self.assertAlmostEqual(xf.GetLocalTransformation(35)[3][0], 10.)
        self.assertNotAlmostEqual(xf.GetLocalTransformation(50)[3][0], 10.)
        self.assertTrue(any(op.GetAttr().GetNumTimeSamples() > 1 for op in xf.GetOrderedXformOps()))

    def test_curve_save_reload_in_fresh_hython(self):
        curve = layers.add_curve(self.host, ('/A',))
        self.key(curve, ((1, 10), (50, 20)))
        layers.rename(curve, 'saved curve')
        expected_active = self.value('/A', 20)
        layers.toggle(curve)
        expected_bypassed = self.value('/A', 20)
        original = hou.hipFile.name()
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
            hip = str(Path(directory) / 'curves.hip')
            try:
                hou.hipFile.save(hip, save_to_recent_files=False)
            finally:
                hou.hipFile.setName(original)
            code = f'''import sys
sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})
import hou
from pxr import UsdGeom
from motion_mixer_v2 import layers
hou.hipFile.load({hip!r}, suppress_save_prompt=True)
host = hou.node({self.host.path()!r})
curve, = layers.curve_nodes(host)
assert curve.userData('mmv2_layer_name') == 'saved curve'
assert curve.evalParm('primpattern') == '/A'
assert curve.isBypassed()
assert [(k.frame(), k.value()) for k in curve.parm('mmv2frame').keyframes()] == [(1., 10.), (50., 20.)]
def value():
    return UsdGeom.Xformable(host.stage().GetPrimAtPath('/A')).GetLocalTransformation(20)[3][0]
assert abs(value() - {expected_bypassed!r}) < 1e-9
layers.toggle(curve)
assert abs(value() - {expected_active!r}) < 1e-9
'''
            result = subprocess.run([str(Path(hou.expandString('$HFS')) / 'bin/hython'), '-c', code],
                                    env=os.environ.copy(), text=True, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_overlap_and_undo_redo(self):
        curve = layers.add_curve(self.host, ('/A',))
        self.key(curve, ((1, 10), (50, 10)))
        self.assertAlmostEqual(self.value('/A', 20), 10.)
        other = layers.add_curve(self.host, ('/A',))
        self.assertTrue(self.host.errors() or self.host.stage() is None)
        self.assertIn('/A', '\n'.join(self.host.errors()))
        layers.remove(other)
        self.assertAlmostEqual(self.value('/A', 20), 10.)
        hou.undos.performUndo()
        self.assertTrue(self.host.stage() is None or self.host.errors())
        hou.undos.performRedo()
        self.assertAlmostEqual(self.value('/A', 20), 10.)
        layers.remove(curve)
        self.assertAlmostEqual(self.value('/A', 20), 20.)
        hou.undos.performUndo()
        self.assertAlmostEqual(self.value('/A', 20), 10.)
        hou.undos.performRedo()
        self.assertAlmostEqual(self.value('/A', 20), 20.)

    def test_playback_does_not_recook(self):
        layers.add_curve(self.host, ('/A',))
        self.value('/A', 1)
        with patch.object(lop, 'cook_retime', wraps=lop.cook_retime) as cook:
            for frame in (2, 7, 13):
                hou.setFrame(frame)
                self.value('/A', 1)
            self.assertEqual(cook.call_count, 0)

    def test_copy_and_reorder_keep_frame_zero_and_undo(self):
        first = layers.add_curve(self.host, ('/A',))
        first.parm('mmv2frame').deleteAllKeyframes()
        self.key(first, ((0, 7), (50, 20)))
        first.parm('mmv2frame').setKeyframeExtrapolation(True, hou.parmExtrapolate.Cycle)
        second = layers.paste(self.host, ('/B',), layers.copy(first))
        self.assertEqual(second.parm('mmv2frame').keyframeExtrapolation(True), hou.parmExtrapolate.Cycle)
        layers.rename(second, '$HIP second')
        hou.setFrame(640)
        ids = [curve.sessionId() for curve in layers.curve_nodes(self.host)]
        hou.undos.clear()
        layers.reorder_curve(self.host, 1, 2)
        self.assertEqual([curve.sessionId() for curve in layers.curve_nodes(self.host)], ids[::-1])
        self.assertEqual(second.userData('mmv2_layer_name'), '$HIP second')
        self.assertEqual([(key.frame(), key.value()) for key in second.parm('mmv2frame').keyframes()],
                         [(0, 7), (50, 20)])
        self.assertEqual(second.parm('mmv2frame').keyframeExtrapolation(True), hou.parmExtrapolate.Cycle)
        hou.undos.performUndo()
        self.assertEqual([curve.sessionId() for curve in layers.curve_nodes(self.host)], ids)
        hou.undos.performRedo()
        self.assertEqual([curve.sessionId() for curve in layers.curve_nodes(self.host)], ids[::-1])

    def test_curve_identity_selects_keys_for_mm_box(self):
        from motion_mixer_v2 import ease
        curve = layers.add_curve(self.host, ('/A',))
        curve.parm('mmv2frame').deleteAllKeyframes()
        self.key(curve, ((0, 0), (25, 10), (50, 50)))
        selection = layers.selected_keyframes({(curve.sessionId(), 25)})
        self.assertEqual(tuple(selection), (curve.parm('mmv2frame'),))
        self.assertEqual(ease.apply(selection, 'both', 50), 1)
        self.assertEqual(curve.parm('mmv2frame').keyframes()[1].expression(), 'bezier()')


if __name__ == '__main__':
    unittest.main()
