import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import hou
from pxr import Sdf

from motion_mixer_v2 import layers, timeline_model


class LayerCacheTest(unittest.TestCase):
    def setUp(self):
        self.old_frame = hou.frame()
        hou.setFrame(1)
        self.network = hou.node('/stage').createNode('subnet', 'layer_cache_test')
        self.addCleanup(self.network.destroy)
        self.addCleanup(hou.setFrame, self.old_frame)
        self.source = self.network.createNode('pythonscript', 'source')
        self.source.addSpareParmTuple(hou.FloatParmTemplate('move', 'Move', 1))
        self.source.addSpareParmTuple(hou.FloatParmTemplate('parentmove', 'Parent move', 1))
        self.source.addSpareParmTuple(hou.FloatParmTemplate('deform', 'Deform', 1))
        self.source.parm('python').set('''from pxr import Gf, UsdGeom
node = hou.pwd()
stage = node.editableStage()
UsdGeom.Xform.Define(stage, '/World').AddTranslateYOp().Set(node.evalParm('parentmove'))
for name, x in (('A', 0), ('B', 4)):
    prim = UsdGeom.Xform.Define(stage, '/World/' + name)
    op = prim.AddTranslateOp()
    op.Set(Gf.Vec3d(x + node.evalParm('move'), 0, 0), 1)
    op.Set(Gf.Vec3d(x + node.evalParm('move') + 2, 0, 0), 8)
mesh = UsdGeom.Mesh.Define(stage, '/World/geometry')
mesh.CreatePointsAttr([Gf.Vec3f(node.evalParm('deform') + hou.frame(), 0, 0)])
''')
        self.host = self.network.createNode('mmv2_motion_retime', 'retime')
        self.host.setInput(0, self.source)
        self.host.parm('outputrangemode').set(1)
        self.host.parmTuple('outputrange').set((1, 8))
        timeline_model.add_row(self.host, paths=('/World/A',))
        self.cache = self.host.node('layer_cache')
        self.assertIsNotNone(self.cache)

    def add_layer(self, path='/World/A'):
        return layers.add(self.host, paths=(path,))

    def output(self):
        stage = self.host.stage()
        self.assertIsNotNone(stage, self.host.errors())
        return stage.Flatten(False).ExportToString()

    def scene_content(self, node, normalize=False):
        source = node.stage().Flatten(False)
        output = Sdf.Layer.CreateAnonymous()
        Sdf.CopySpec(source, Sdf.Path('/World'), output, Sdf.Path('/World'))
        text = output.ExportToString()
        return re.sub(r'int\[\] HoudiniPrimEditorNodes = \[.*?\]', 'HoudiniPrimEditorNodes', text) if normalize else text

    def force_cook(self, reuse):
        if not reuse:
            self.cache.destroyCachedUserData('mmv2_layer_cache', must_exist=False)
        self.cache.invalidateOutput()
        return self.output()

    def assert_cached_matches_native(self, label):
        actual = self.output()
        hit = self.force_cook(True)
        native = self.force_cook(False)
        self.assertEqual(actual, native, label)
        self.assertEqual(hit, native, label)

    def test_seeded_edits_match_native_output(self):
        rng = random.Random(20261112)
        self.add_layer()
        self.add_layer('/World/B')
        self.assert_cached_matches_native('initial')
        for i in range(200):
            items = list(layers.nodes(self.host))
            kind = i % 8
            if kind == 0:
                layer = rng.choice(items)
                if rng.randrange(4) == 0:
                    layer.parm('primpattern').set(rng.choice(('/World/A', '/World/B', '/World/A /World/B')))
                else:
                    layer.parm(rng.choice(('tx', 'ty', 'rz'))).set(rng.randrange(-10, 11) / 3)
            elif kind == 1:
                layer = rng.choice(items)
                parm = layer.parm(rng.choice(('tx', 'ty', 'rz')))
                keys = []
                for frame in (1, 8):
                    key = hou.Keyframe()
                    key.setFrame(frame)
                    key.setValue(rng.randrange(-10, 11) / 3)
                    key.setExpression('linear()', hou.exprLanguage.Hscript)
                    keys.append(key)
                parm.setKeyframes(keys)
                extrapolation = rng.choice((hou.parmExtrapolate.Hold, hou.parmExtrapolate.Cycle))
                parm.setKeyframeExtrapolation(True, extrapolation)
                parm.setKeyframeExtrapolation(False, extrapolation)
            elif kind == 2:
                layer = rng.choice(items)
                layer.bypass(not layer.isBypassed())
            elif kind == 3:
                if len(items) < 4:
                    self.add_layer(rng.choice(('/World/A', '/World/B')))
                else:
                    layers.remove(rng.choice(items))
            elif kind == 4 and len(items) > 1:
                first, second = rng.sample(range(len(items)), 2)
                items[first], items[second] = items[second], items[first]
                upstream = self.host.node('layers/layer_break')
                for layer in items:
                    layer.setInput(0, upstream)
                    upstream = layer
                self.host.node('layers/layer_tail').setInput(0, upstream)
            elif kind == 5:
                self.source.parm(rng.choice(('move', 'parentmove'))).set(rng.randrange(-9, 10) / 4)
            elif kind == 6:
                self.source.parm('deform').set(rng.randrange(-9, 10) / 4)
            else:
                hou.setFrame(rng.randrange(1, 9))
            self.assert_cached_matches_native((i, kind))
            self.assertEqual(self.scene_content(self.host.node('layers/layer_tail')),
                             self.scene_content(self.host), (i, kind))

    def test_empty_and_all_bypassed(self):
        self.assert_cached_matches_native('no layers')
        first = self.add_layer()
        second = self.add_layer('/World/B')
        self.assert_cached_matches_native('layers active')
        self.assertEqual(self.scene_content(second), self.scene_content(self.host))
        first.bypass(True)
        second.bypass(True)
        self.assert_cached_matches_native('all bypassed')
        second.bypass(False)
        second.parm('tx').set(2)
        self.assert_cached_matches_native('one enabled')
        layers.remove(second)
        layers.remove(first)
        self.assert_cached_matches_native('removed all')

    def test_external_expression_and_duplicate(self):
        layer = self.add_layer()
        control = self.network.createNode('null', 'control')
        control.addSpareParmTuple(hou.FloatParmTemplate('offset', 'Offset', 1))
        control.parm('offset').set(2)
        layer.parm('tx').setExpression('ch("../../../control/offset")', hou.exprLanguage.Hscript)
        before = self.output()
        self.force_cook(True)
        control.parm('offset').set(5)
        after = self.output()
        self.assertNotEqual(before, after)
        self.assert_cached_matches_native('external expression')
        duplicate, = hou.copyNodesTo((self.host,), self.network)
        duplicate.setInput(0, self.source)
        self.assertEqual(self.scene_content(duplicate, True), self.scene_content(self.host, True))

    def test_geometry_only_input_reuses_native_layers(self):
        layer = self.add_layer()
        layer.parm('tx').set(2)
        self.output()
        self.assertIsNotNone(self.cache.cachedUserData('mmv2_layer_cache'))
        before = layer.cookCount()
        old = self.output()
        self.source.parm('deform').set(5)
        changed = self.output()
        self.assertNotEqual(old, changed)
        self.assertEqual(layer.cookCount(), before)
        self.assertEqual(changed, self.force_cook(False))

    def test_layer_reuse_after_retime_cache_rebuild(self):
        layer = self.add_layer()
        layer.parm('tx').set(2)
        self.output()
        self.host.parm('start1').set(self.host.parm('start1').eval() + 1)
        self.output()
        before = layer.cookCount()
        self.source.parm('deform').set(7)
        result = self.output()
        self.assertEqual(layer.cookCount(), before)
        self.assertEqual(result, self.force_cook(False))

    def test_budget_reports_eviction_without_warning(self):
        timeline_model.add_row(self.host, paths=('/World/B',))
        with patch('motion_mixer_v2.retime.CACHE_BYTES', 3000), \
                self.assertLogs('motion_mixer_v2.lop', level='DEBUG') as log:
            result = self.output()
            self.assertTrue(any('Retime cache budget:' in message for message in log.output))
            stats = self.host.cachedUserData('mmv2_retime_cache_stats')
            self.assertGreater(stats['evicted'] + stats['skipped'], 0)
            self.assertLessEqual(stats['bytes'], 3000)
            self.assertTrue(any('Retime cache budget:' in message
                                for message in self.host.node('retime').messages()))
            self.assertTrue(any('Retime cache budget:' in message for message in self.host.messages()))
            self.assertFalse(self.host.warnings())
            self.assertFalse(self.host.node('retime').warnings())
            self.host.node('retime').invalidateOutput()
            self.assertEqual(result, self.output())

    def test_undo_redo_after_cache_hit(self):
        layer = self.add_layer()
        old = self.output()
        self.force_cook(True)
        hou.undos.clear()
        with hou.undos.group('Edit layer'):
            layer.parm('tx').set(3)
        changed = self.output()
        self.assertNotEqual(changed, old)
        self.force_cook(True)
        hou.undos.performUndo()
        self.assertEqual(self.output(), old)
        self.assert_cached_matches_native('undo')
        hou.undos.performRedo()
        self.assertEqual(self.output(), changed)
        self.assert_cached_matches_native('redo')

    def test_save_reopen_after_cache_hit(self):
        layer = self.add_layer()
        layer.parm('tx').set(3)
        self.output()
        expected = self.scene_content(self.host, True)
        self.force_cook(True)
        with tempfile.TemporaryDirectory(prefix='mmv2-layer-cache-') as directory:
            hip = str(Path(directory) / 'scene.hip')
            original = hou.hipFile.name()
            try:
                hou.hipFile.save(hip, save_to_recent_files=False)
            finally:
                hou.hipFile.setName(original)
            code = f"""import hou, re
from motion_mixer_v2 import layers
from pxr import Sdf
def content(node):
    source = node.stage().Flatten(False)
    output = Sdf.Layer.CreateAnonymous()
    Sdf.CopySpec(source, Sdf.Path('/World'), output, Sdf.Path('/World'))
    return re.sub(r'int\\[\\] HoudiniPrimEditorNodes = \\[.*?\\]', 'HoudiniPrimEditorNodes', output.ExportToString())
hou.hipFile.load({hip!r}, suppress_save_prompt=True, ignore_load_warnings=True)
node = hou.node({self.host.path()!r})
assert content(node) == {expected!r}, node.errors()
cache = node.node('layer_cache')
cache.invalidateOutput()
assert content(node) == {expected!r}, node.errors()
layer, = layers.nodes(node)
layer.parm('tx').set(4)
assert content(node) != {expected!r}, node.errors()
"""
            result = subprocess.run([str(Path(hou.getenv('HFS')) / 'bin/hython'), '-c', code],
                                    env=os.environ.copy(), capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
