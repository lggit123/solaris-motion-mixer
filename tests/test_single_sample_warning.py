import unittest

import hou
from pxr import Usd, UsdGeom

from motion_mixer_v2 import lop, timeline_model as model
from motion_mixer_v2.retime import Row


class SingleSampleWarningTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'single_sample_test')
        self.addCleanup(self.network.destroy)
        self.addCleanup(hou.setFrame, hou.frame())
        hou.setFrame(8)
        self.source = self.network.createNode('pythonscript', 'source')
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(stage, '/Product/Bolt').AddTranslateXOp()
op.Set(0., 1)
op.Set(24., 25)
''')
        self.host = self.network.createNode('mmv2_motion_retime', 'retime')
        self.host.parm('outputrangemode').set(1)
        self.host.parmTuple('outputrange').deleteAllKeyframes()
        self.host.parmTuple('outputrange').set((1, 25))
        self.host.setInput(0, self.source)
        model.add_row(self.host, paths=('/Product/Bolt',))
        self.host.parm('start1').set(4)

    def warning(self):
        self.host.stage()
        self.assertFalse(self.host.errors())
        return '\n'.join(self.host.warnings())

    def test_timeshift_warning_and_cache_invalidation(self):
        shift = self.network.createNode('timeshift')
        shift.setInput(0, self.source)
        shift.parm('primpattern').set('/Product/Bolt')
        shift.parm('frame').setExpression('$F')
        self.host.setInput(0, shift)
        self.assertIn(shift.path(), self.warning())
        self.host.stage(frame=12)
        self.assertEqual(hou.frame(), 8)
        self.assertIn(shift.path(), '\n'.join(self.host.warnings()))
        row = model.collect(self.host, upstream=False)[0].rows[0]
        self.assertIn(shift.path(), row.warning)
        self.assertIn(shift.path(), self.warning())
        shift.bypass(True)
        self.assertEqual('', self.warning())
        self.assertFalse(model.collect(self.host, upstream=False)[0].rows[0].warning)
        shift.bypass(False)
        self.assertIn(shift.path(), self.warning())

    def test_single_sample_xform_warning(self):
        transform = self.network.createNode('xform')
        transform.setInput(0, self.source)
        transform.parm('primpattern').set('/Product/Bolt')
        transform.parm('sample_behavior').set('single')
        transform.parm('tx').setExpression('$F')
        self.host.setInput(0, transform)
        self.assertIn(transform.path(), self.warning())

    def test_static_full_and_single_at_other_time(self):
        self.assertEqual('', self.warning())
        for statement in ("op.Set(3.)", "op.Set(3., 2)"):
            self.source.parm('python').set("""from pxr import UsdGeom
stage = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(stage, '/Product/Bolt').AddTranslateXOp()
""" + statement)
            self.assertEqual('', self.warning())

    def test_time_code_rate_and_ancestor_reset(self):
        stage = Usd.Stage.CreateInMemory()
        stage.SetTimeCodesPerSecond(hou.fps() * 2)
        parent = UsdGeom.Xform.Define(stage, '/Product')
        parent.AddTranslateXOp().Set(2., 16)
        child = UsdGeom.Xform.Define(stage, '/Product/Bolt')
        row = Row(('/Product/Bolt',), 1, 24, reverse=True)
        self.assertTrue(lop._single_sample_warnings(None, stage, lop.read_motion(stage, row.paths), [(1, row)], {}, 1, 25))
        child.SetResetXformStack(True)
        self.assertFalse(lop._single_sample_warnings(None, stage, lop.read_motion(stage, row.paths), [(1, row)], {}, 1, 25))

    def test_identity_and_current_sample(self):
        self.source.parm('python').set("""from pxr import UsdGeom
stage = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(stage, '/Product/Bolt').AddTranslateXOp()
op.Set(3., hou.frame())
""")
        stage = self.source.stage()
        rate = hou.fps() / stage.GetTimeCodesPerSecond()
        start = stage.GetStartTimeCode() * rate if stage.HasAuthoredTimeCodeRange() else 1
        duration = ((stage.GetEndTimeCode() - stage.GetStartTimeCode()) * rate
                    if stage.HasAuthoredTimeCodeRange() else 24)
        self.host.parm('start1').set(start)
        self.host.parm('duration1').set(duration)
        self.assertEqual('', self.warning())
        self.host.parm('reverse1').set(True)
        self.assertTrue(self.warning())


if __name__ == '__main__':
    unittest.main()
