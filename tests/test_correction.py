import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import hou

from motion_mixer_v2.correction import create_correction, localize_shelf
from motion_mixer_v2.strings import tr


class CorrectionTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'correction_test')
        self.addCleanup(self.network.destroy)
        self.source = self.network.createNode('pythonscript')
        self.source.parm('python').set("from pxr import UsdGeom\ns=hou.pwd().editableStage()\nUsdGeom.Xform.Define(s, '/A')\nUsdGeom.Xform.Define(s, '/B')")
        self.downstream = self.network.createNode('null')
        self.downstream.setInput(0, self.source)
        self.downstream.setDisplayFlag(True)

    def test_native_node_only_connects_new_branch(self):
        selected = hou.selectedNodes()
        correction = create_correction(self.source, ('/A', '/B'))
        self.assertEqual(correction.type().name(), 'xform')
        self.assertIsNone(correction.type().definition())
        self.assertEqual(correction.input(0), self.source)
        self.assertEqual(correction.evalParm('primpattern'), '/A /B')
        self.assertEqual(correction.evalParm('xformdescription'), correction.name())
        self.assertEqual(correction.evalParm('usexformcommonapi'), 0)
        self.assertEqual(self.downstream.input(0), self.source)
        self.assertTrue(self.downstream.isDisplayFlagSet())
        self.assertFalse(correction.isDisplayFlagSet())
        self.assertEqual(hou.selectedNodes(), selected)
        defaults = self.network.createNode('xform')
        for parm in correction.parms():
            if parm.name() not in ('primpattern', 'xformdescription', 'usexformcommonapi'):
                self.assertEqual(parm.eval(), defaults.parm(parm.name()).eval(), parm.name())
                self.assertEqual([k.asCode() for k in parm.keyframes()],
                                 [k.asCode() for k in defaults.parm(parm.name()).keyframes()], parm.name())
        self.assertIsNotNone(correction.stage())
        self.assertFalse(correction.errors(), correction.errors())

    def test_selected_lop_and_scene_graph_selection(self):
        self.source.setSelected(True, clear_all_selected=True)
        network = hou.node('/stage')
        previous = network.selection()
        self.addCleanup(network.setSelection, previous)
        network.setSelection(('/B', '/A'))
        correction = create_correction()
        self.assertEqual(correction.input(0), self.source)
        self.assertEqual(correction.evalParm('primpattern').split(), list(network.selection()))

    def test_empty_selection_does_not_create_node(self):
        before = self.network.children()
        with self.assertRaises(ValueError) as caught:
            create_correction(self.source, ())
        self.assertEqual(str(caught.exception), tr('no_selection'))
        self.assertEqual(self.network.children(), before)

    def test_shelf_localizes_from_strings_without_changing_package(self):
        root = Path(__file__).resolve().parents[1]
        shelf = root / 'houdini/toolbar/motion_mixer_v2.shelf'
        before = shelf.read_bytes()
        hou.shelves.loadFile(str(shelf))
        for lang in ('zh', 'en'):
            with patch.dict(os.environ, {'MOTION_MIXER_V2_LANG': lang}):
                localize_shelf()
                tool = hou.shelves.tool('mmv2_create_correction')
                self.assertEqual(tool.label(), tr('create_correction'))
        self.assertEqual(shelf.read_bytes(), before)
        self.assertEqual(len(hou.shelves.shelves()['motion_mixer_v2'].tools()), 1)

    def test_shelf_localization_failure_only_logs_warning(self):
        for target in ('shutil.copyfile', 'hou.shelves.loadFile', 'hou.shelves.tool'):
            with self.subTest(target=target):
                with patch('motion_mixer_v2.correction.' + target,
                           side_effect=RuntimeError('injected shelf failure')):
                    with self.assertLogs('motion_mixer_v2.correction', level='WARNING') as log:
                        localize_shelf()
                self.assertIn('injected shelf failure', log.output[0])

    def test_ready_defers_package_callback_and_handles_registration_failure(self):
        hdefereval = SimpleNamespace(executeDeferredAfterWaiting=Mock())
        ready = Path(__file__).resolve().parents[1] / 'houdini/python3.13libs/ready.py'
        with patch.dict(sys.modules, {'hdefereval': hdefereval}), patch('hou.isUIAvailable', return_value=True):
            with patch.object(hdefereval, 'executeDeferredAfterWaiting') as defer:
                runpy.run_path(str(ready))
                defer.assert_called_once_with(localize_shelf, 1)
                callback = defer.call_args.args[0]
            with patch.object(hdefereval, 'executeDeferredAfterWaiting',
                              side_effect=RuntimeError('injected registration failure')):
                with self.assertLogs('motion_mixer_v2.correction', level='WARNING') as log:
                    runpy.run_path(str(ready))
                self.assertIn('injected registration failure', log.output[0])
        callback()
        with patch('hou.isUIAvailable', return_value=False):
            with patch.object(hdefereval, 'executeDeferredAfterWaiting') as defer:
                runpy.run_path(str(ready))
                defer.assert_not_called()

    def test_ready_coexists_with_other_packages_in_real_headless_startup(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory(prefix='startup-') as folder:
            folder = Path(folder)
            first, last = folder / 'first', folder / 'last'
            for package in (first, last):
                (package / 'python3.13libs').mkdir(parents=True)
                (package / 'python3.13libs/ready.py').write_text('pass\n')
            marker = folder / 'ready-calls.txt'
            (first / 'python3.13libs/pythonrc.py').write_text(
                'import sys\n'
                'def record_ready(frame, event, arg):\n'
                '    if event == "call" and frame.f_code.co_filename.endswith("/ready.py"):\n'
                f'        with open({str(marker)!r}, "a") as output:\n'
                '            output.write(frame.f_code.co_filename + "\\n")\n'
                'sys.setprofile(record_ready)\n')
            env = dict(os.environ, HOUDINI_USER_PREF_DIR=str(folder / 'prefs' / '__HVER__'),
                       HOUDINI_PATH=f'{first}:{root / "houdini"}:{last}:&')
            subprocess.run([sys.executable, '-c',
                            'import sys, hou; sys.setprofile(None); assert not hou.isUIAvailable()'],
                           env=env, check=True, capture_output=True, text=True)
            calls = marker.read_text().splitlines()
            for package in (first, root / 'houdini', last):
                self.assertEqual(calls.count(str(package / 'python3.13libs/ready.py')), 1, calls)


if __name__ == '__main__':
    unittest.main()
