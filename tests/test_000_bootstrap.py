"""Load this checkout before unittest discovers the other test modules."""
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['HOUDINI_PATH'] = f'{ROOT / "houdini"}:&'
os.environ['PYTHONPATH'] = os.pathsep.join((str(ROOT / 'src'), str(ROOT)))
sys.path.insert(0, str(ROOT / 'src'))

import hou
import motion_mixer_v2

hou.hda.installFile(str(ROOT / 'houdini/otls/motion_mixer_v2.hda'),
                    change_oplibraries_file=False, force_use_assets=True)


class BootstrapTest(unittest.TestCase):
    def test_source_and_definitions_come_from_this_checkout(self):
        self.assertTrue(Path(motion_mixer_v2.__file__).resolve().is_relative_to(ROOT / 'src'))
        for name in ('mmv2_motion_retime', 'mm_stage_merge'):
            definition = hou.nodeType(hou.lopNodeTypeCategory(), name).definition()
            self.assertEqual(Path(definition.libraryFilePath()).resolve(),
                             ROOT / 'houdini/otls/motion_mixer_v2.hda')
