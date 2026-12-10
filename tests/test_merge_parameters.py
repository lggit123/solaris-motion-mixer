import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import hou


class MergeParametersTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'merge_parameters')
        self.addCleanup(self.network.destroy)
        source = self.network.createNode('pythonscript')
        source.parm('python').set("from pxr import UsdGeom\nop=UsdGeom.Xform.Define(hou.pwd().editableStage(),'/P').AddTranslateXOp()\nop.Set(0.,0)\nop.Set(4.,4)\n")
        self.merge = self.network.createNode('mm_stage_merge')
        self.merge.setInput(0, source)
        self.merge.setInput(1, source)
        self.merge.parm('outputrangemode').set(1)
        self.merge.parmTuple('outputrange').deleteAllKeyframes()
        self.merge.parmTuple('outputrange').set((0, 4))

    def test_only_output_range_is_exposed_in_both_languages(self):
        import hashlib
        root = Path(__file__).resolve().parents[1]
        libraries = [root/'houdini'/directory/'motion_mixer_v2.hda' for directory in ('otls','localized/zh')]
        hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in libraries]
        for library in libraries:
            definitions = {definition.nodeTypeName(): definition
                           for definition in hou.hda.definitionsInFile(str(library))}
            self.assertIn('mm_stage', definitions)
            self.assertIn('mm_layer', definitions)
            self.assertNotIn('mmv2_final_pose_merge', definitions)
            self.assertEqual(definitions['mm_stage'].description(), 'mm_stage')
            self.assertEqual(definitions['mm_layer'].description(), 'mm_layer')
        shelf = (root/'houdini'/'toolbar'/'motion_mixer_v2.shelf').read_text(encoding='utf-8')
        self.assertNotIn('mmv2_final_pose_merge', shelf)
        self.assertNotIn('Final Pose Merge', shelf)
        loaded = set(hou.hda.loadedFiles())
        types = [hou.nodeType(hou.lopNodeTypeCategory(), name) for name in ('mm_layer', 'mm_stage', 'mmv2_motion_retime', 'mm_stage_merge')]
        current = [node_type.definition().libraryFilePath() for node_type in types]
        preferred = [(definition,definition.isPreferred()) for node_type in types for definition in node_type.allInstalledDefinitions()]
        try:
            for language, label in (('zh', '输出帧范围'), ('en', 'Output frame range')):
                with patch.dict(os.environ, MOTION_MIXER_V2_LANG=language):
                    node = self.network.createNode('mm_stage')
                    self.assertEqual(node.type().description(), 'mm_stage')
                    self.assertEqual(node.parmTuple('outputrange').parmTemplate().label(), label)
                    self.assertEqual([p.name() for p in node.parmTemplateGroup().entries()], ['outputrangemode', 'outputrange'])
                    for name in ('streams','objects1','takeover1','transition1','weight1'):
                        self.assertIsNone(node.parm(name))
        finally:
            for library in libraries:
                if str(library) not in loaded and str(library) in hou.hda.loadedFiles():
                    hou.hda.uninstallFile(str(library), change_oplibraries_file=False)
            for definition,flag in preferred:
                definition.setIsPreferred(flag)
        self.assertEqual(current,[node_type.definition().libraryFilePath() for node_type in types])
        self.assertEqual(hashes,[hashlib.sha256(p.read_bytes()).hexdigest() for p in libraries])

    def test_multiple_inputs_need_no_parameter_groups(self):
        for index in range(2, 6):
            self.merge.setInput(index, self.merge.input(0))
        stage = self.merge.stage()
        self.assertIsNotNone(stage, self.merge.errors())
        self.assertFalse(self.merge.errors())
        self.assertEqual(stage.GetAttributeAtPath('/P.xformOp:translate:mmv2FinalPose').GetTimeSamples(), [0,1,2,3,4])
        self.merge.setInput(2, None)
        self.assertIsNone(self.merge.stage())
        self.assertTrue(self.merge.errors())

    def test_saved_range_and_connections_survive_reopen_in_both_locales(self):
        with tempfile.TemporaryDirectory(prefix='brief14-reopen-') as directory:
            hip = Path(directory) / 'merge.hiplc'
            original = hou.hipFile.name()
            try:
                hou.hipFile.save(str(hip), save_to_recent_files=False)
            finally:
                hou.hipFile.setName(original)
            for locale in ('zh_CN.UTF-8', 'C'):
                code = f'''import hou
hou.hipFile.load({str(hip)!r}, suppress_save_prompt=True)
node=hou.node({self.merge.path()!r})
assert node.evalParmTuple('outputrange') == (0,4)
assert len(node.inputs()) == 2
assert node.stage() is not None and not node.errors(), node.errors()
print('REOPEN_OK')
'''
                env = {k:v for k,v in os.environ.items() if k not in ('LANGUAGE','LC_ALL','LC_MESSAGES','MOTION_MIXER_V2_LANG')}
                env.update(LANG=locale, QT_QPA_PLATFORM='offscreen')
                result = subprocess.run([str(Path(hou.getenv('HFS'))/'bin/hython'), '-c', code], env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
                self.assertIn('REOPEN_OK', result.stdout)
