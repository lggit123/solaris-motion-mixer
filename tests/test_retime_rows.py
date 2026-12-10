from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hou

from motion_mixer_v2 import timeline_model as model
from motion_mixer_v2.lop import rows_from_node, speed
from motion_mixer_v2.strings import tr
from test_houdini import _scene_text


class RetimeRowsTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(hou.setFps, hou.fps())
        hou.setFps(24)
        self.network = hou.node('/stage').createNode('subnet', 'brief17_test')
        self.addCleanup(self.network.destroy)
        self.source = self.network.createNode('pythonscript')
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/A', '/Product/B'):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateXOp()
    op.Set(0., 1)
    op.Set(24., 25)
''')
        self.node = self.network.createNode('mmv2_motion_retime')
        self.node.setInput(0, self.source)
        self.node.parm('outputrangemode').set(1)
        self.node.parmTuple('outputrange').deleteAllKeyframes()
        self.node.parmTuple('outputrange').set((1, 25))

    def test_rows_plus_uses_panel_selection_and_keeps_existing_targets(self):
        rows = self.node.parm('rows')
        rows.insertMultiParmInstance(0)
        self.node.parm('target1').set('/Product/A')
        self.node.parm('duration1').set(24)
        rows.insertMultiParmInstance(1)
        with patch.object(model, 'selected_paths', return_value=('/Product/B', '/Product/A')):
            rows.pressButton()
        self.assertEqual(self.node.evalParm('rows'), 2)
        self.assertEqual([self.node.evalParm(f'target{i}') for i in (1, 2)],
                         ['/Product/A', '/Product/B'])
        self.assertIsNotNone(self.node.stage(), self.node.errors())
        self.assertFalse(self.node.errors())

    def test_callback_accepts_injected_selection_provider(self):
        self.node.parm('rows').insertMultiParmInstance(0)
        provider = lambda node: ('/Product/B', '/Product/A')
        model.rows_changed({'node': self.node}, selection_provider=provider)
        self.assertEqual(self.node.evalParm('rows'), 2)
        self.assertEqual(self.node.evalParm('target1'), '/Product/A')
        self.assertEqual(self.node.evalParm('target2'), '/Product/B')
        index = model.add_row(self.node, paths=provider(self.node))
        self.assertIsNone(index)
        self.assertEqual(self.node.evalParm('rows'), 2)

    def test_selection_add_skips_only_explicit_rows_and_reports_paths(self):
        self.node.parm('rows').set(3)
        self.node.setParms({'target1': '/Product/*', 'target2': '/Product/A',
                            'target3': '/Product/A /Product/B'})
        with patch.object(hou, 'isUIAvailable', return_value=True), patch.object(hou, 'ui', create=True) as ui:
            index = model.add_row(self.node, ('/Product/B', '/Product/A', '/Product/B'))
        self.assertEqual(index, 4)
        self.assertEqual(self.node.evalParm('rows'), 4)
        self.assertEqual(self.node.evalParm('target4'), '/Product/B')
        self.assertEqual(self.node.evalParm('duration4'), 24)
        ui.setStatusMessage.assert_called_once_with(tr('selection_skipped', paths='/Product/A, /Product/B'))
        hou.undos.clear()
        self.assertIsNone(model.add_row(self.node, ('/Product/A', '/Product/B')))
        self.assertEqual(self.node.evalParm('rows'), 4)
        self.assertEqual(len(hou.undos.undoLabels()), 0)

    def test_all_duplicate_rows_plus_removes_unused_new_rows_and_undo_redo(self):
        model.add_row(self.node, ('/Product/A', '/Product/B'))
        with hou.undos.group('BRIEF21 duplicate selection'):
            self.node.parm('rows').insertMultiParmInstance(2)
            model.rows_changed({'node': self.node}, selection_provider=lambda node: ('/Product/A', '/Product/B'))
        self.assertEqual(self.node.evalParm('rows'), 2)
        hou.undos.performUndo()
        self.assertEqual(self.node.evalParm('rows'), 2)
        hou.undos.performRedo()
        self.assertEqual(self.node.evalParm('rows'), 2)
        self.node.parm('rows').insertMultiParmInstance(2)
        model.rows_changed({'node': self.node}, selection_provider=lambda node: ())
        self.assertEqual(self.node.evalParm('rows'), 3)
        self.assertEqual(self.node.evalParm('target3'), '')

    def test_new_row_duration_uses_own_ops_and_is_saved_as_a_number(self):
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path, first, last in (('/Product/A', 10, 70), ('/Product/A/Child', -100, 500),
                          ('/Product/B', 22, 118)):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateXOp()
    op.Set(0., first)
    op.Set(24., last)
''')
        metadata = self.network.createNode('configurelayer')
        metadata.setInput(0, self.source)
        for name in ('timepersecond', 'starttime', 'endtime'):
            metadata.parm(name).deleteAllKeyframes()
        metadata.setParms({'settimepersecond': True, 'timepersecond': 48,
                           'setstarttime': True, 'starttime': 0,
                           'setendtime': True, 'endtime': 400})
        self.node.setInput(0, metadata)
        model.add_row(self.node, ('/Product/A', '/Product/B'))
        self.assertEqual([self.node.evalParm(f'duration{i}') for i in (1, 2)], [30, 48])
        for index in (1, 2):
            with self.assertRaises(hou.OperationFailed):
                self.node.parm(f'duration{index}').expression()
        self.source.parm('python').set(self.source.evalParm('python').replace('10, 70', '10, 190'))
        self.assertEqual(self.node.evalParm('duration1'), 30)

    def test_rows_plus_initializes_each_duration_and_static_uses_stage_range(self):
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
op = UsdGeom.Xform.Define(stage, '/Product/A').AddTranslateXOp()
op.Set(0., 10)
op.Set(24., 70)
UsdGeom.Xform.Define(stage, '/Product/B').AddTranslateXOp().Set(2.)
child = UsdGeom.Xform.Define(stage, '/Product/B/Child').AddTranslateXOp()
child.Set(0., -100)
child.Set(1., 500)
''')
        metadata = self.network.createNode('configurelayer')
        metadata.setInput(0, self.source)
        for name in ('timepersecond', 'starttime', 'endtime'):
            metadata.parm(name).deleteAllKeyframes()
        metadata.setParms({'settimepersecond': True, 'timepersecond': 48,
                           'setstarttime': True, 'starttime': 20,
                           'setendtime': True, 'endtime': 180})
        self.node.setInput(0, metadata)
        self.node.parm('rows').insertMultiParmInstance(0)
        model.rows_changed({'node': self.node}, selection_provider=lambda node: ('/Product/B', '/Product/A'))
        self.assertEqual([self.node.evalParm(f'duration{i}') for i in (1, 2)], [30, 80])

    def test_batch_plus_rows_are_editable_and_cook(self):
        rows = self.node.parm('rows')
        rows.insertMultiParmInstance(0)
        with patch.object(model, 'selected_paths', return_value=('/Product/A', '/Product/B')):
            rows.pressButton()
        self.assertEqual(self.node.evalParm('rows'), 2)
        rows.insertMultiParmInstance(2)
        with patch.object(model, 'selected_paths', return_value=('/Product/B',)):
            rows.pressButton()
        self.assertEqual(self.node.evalParm('rows'), 2)
        self.assertEqual([self.node.evalParm(f'target{i}') for i in (1, 2)],
                         ['/Product/A', '/Product/B'])
        self.assertIsNotNone(self.node.stage(), self.node.errors())

    def test_rows_plus_without_selection_is_passthrough(self):
        self.node.parm('rows').insertMultiParmInstance(0)
        with patch.object(model, 'selected_paths', return_value=()):
            self.node.parm('rows').pressButton()
        self.assertEqual(self.node.evalParm('target1'), '')
        self.assertIsNotNone(self.node.stage(), self.node.errors())
        self.assertFalse(self.node.errors())
        self.assertEqual(_scene_text(self.node.stage()), _scene_text(self.source.stage()))

    def test_rows_plus_batch_callback_is_one_undo_step(self):
        rows = self.node.parm('rows')
        rows.insertMultiParmInstance(0)
        hou.undos.clear()
        with patch.object(model, 'selected_paths', return_value=('/Product/A', '/Product/B')):
            rows.pressButton()
        self.assertEqual(self.node.evalParm('rows'), 2)
        self.assertEqual([self.node.evalParm(f'target{i}') for i in (1, 2)],
                         ['/Product/A', '/Product/B'])
        self.assertEqual(len(hou.undos.undoLabels()), 1)
        hou.undos.performUndo()
        self.assertEqual(self.node.evalParm('rows'), 1)
        self.assertEqual(self.node.evalParm('target1'), '')
        hou.undos.performRedo()
        self.assertEqual(self.node.evalParm('rows'), 2)
        self.assertEqual([self.node.evalParm(f'target{i}') for i in (1, 2)],
                         ['/Product/A', '/Product/B'])

    def test_blank_rows_ignore_timing_and_preserve_original_speed_index(self):
        self.node.parm('rows').set(3)
        self.node.setParms({'target1': '  \t ', 'duration1': 0,
                            'target2': '/Product/A', 'duration2': 12,
                            'target3': '', 'easein3': -10})
        rows = rows_from_node(self.node, self.source.stage())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].paths, ('/Product/A',))
        self.assertEqual(speed(self.node, 1), 0.)
        self.assertEqual(speed(self.node, 2), 2.)
        self.assertEqual(speed(self.node, 3), 0.)
        stage = self.node.stage()
        self.assertIsNotNone(stage, self.node.errors())
        self.assertFalse(self.node.errors())
        self.assertEqual(stage.GetAttributeAtPath('/Product/A.xformOp:translateX').Get(13), 24.)
        self.assertEqual(stage.GetAttributeAtPath('/Product/B.xformOp:translateX').Get(13), 12.)

    def test_nonempty_unmatched_target_still_errors_at_original_row(self):
        self.node.parm('rows').set(2)
        self.node.parm('target2').set('/Missing')
        self.assertIsNone(self.node.stage())
        self.assertIn('/Missing', '\n'.join(self.node.errors()))
        with self.assertRaises(ValueError) as error:
            rows_from_node(self.node, self.source.stage())
        self.assertIn('/Missing', str(error.exception))

    def test_deleting_row_does_not_fill_existing_empty_row(self):
        rows = self.node.parm('rows')
        rows.set(2)
        rows.removeMultiParmInstance(1)
        with patch.object(model, 'selected_paths', return_value=('/Product/A',)):
            rows.pressButton()
        self.assertEqual(self.node.evalParm('target1'), '')

    def test_loaded_node_and_undo_redo_keep_new_row_tracking(self):
        self.node.parm('rows').set(1)
        self.node.parm('target1').set('/Product/A')
        self.node.parm('duration1').set(24)
        with tempfile.TemporaryDirectory(prefix='mmv2-brief17-') as directory:
            saved = str(Path(directory) / 'retime.cpio')
            self.network.saveItemsToFile((self.node,), saved)
            existing = set(self.network.children())
            self.network.loadItemsFromFile(saved)
            loaded, = set(self.network.children()).difference(existing)
        loaded.setInput(0, self.source)
        with hou.undos.group('BRIEF17 add selected row'):
            loaded.parm('rows').insertMultiParmInstance(1)
            with patch.object(model, 'selected_paths', return_value=('/Product/B',)):
                loaded.parm('rows').pressButton()
        self.assertEqual(loaded.evalParm('target2'), '/Product/B')
        hou.undos.performUndo()
        self.assertEqual(loaded.evalParm('rows'), 1)
        hou.undos.performRedo()
        self.assertEqual(loaded.evalParm('target2'), '/Product/B')
        loaded.parm('rows').insertMultiParmInstance(2)
        with patch.object(model, 'selected_paths', return_value=('/Product/A',)):
            loaded.parm('rows').pressButton()
        self.assertEqual(loaded.evalParm('rows'), 2)

    def test_both_hda_libraries_have_retime_rows_callback(self):
        root = Path(__file__).resolve().parents[1] / 'houdini'
        for directory in ('otls', 'localized/zh'):
            with self.subTest(library=directory):
                definitions = hou.hda.definitionsInFile(str(root / directory / 'motion_mixer_v2.hda'))
                retime = next(d for d in definitions if d.nodeTypeName() == 'mmv2_motion_retime')
                template = retime.parmTemplateGroup().find('rows')
                self.assertTrue(template.scriptCallback())
                self.assertEqual(template.scriptCallbackLanguage(), hou.scriptLanguage.Python)
                duration = retime.parmTemplateGroup().find('duration#')
                self.assertEqual(duration.defaultValue(), (0.,))
                self.assertEqual(duration.defaultExpression(), ('',))
                original = self.node.type().definition().libraryFilePath()
                try:
                    hou.hda.installFile(str(root / directory / 'motion_mixer_v2.hda'),
                                        change_oplibraries_file=False, force_use_assets=True)
                    node = self.network.createNode('mmv2_motion_retime')
                    node.setInput(0, self.source)
                    node.parm('rows').insertMultiParmInstance(0)
                    with patch.object(model, 'selected_paths', return_value=('/Product/B',)):
                        node.parm('rows').pressButton()
                    self.assertEqual(node.evalParm('target1'), '/Product/B')
                    self.assertIsNotNone(node.stage(), node.errors())
                    self.assertFalse(node.errors())
                finally:
                    hou.hda.installFile(original, change_oplibraries_file=False, force_use_assets=True)


if __name__ == '__main__':
    unittest.main()
