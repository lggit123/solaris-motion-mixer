from pathlib import Path
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import hou
from pxr import Gf, UsdGeom

from motion_mixer_v2 import layers, lop, timeline_model as model
from motion_mixer_v2.strings import tr


class LayersTest(unittest.TestCase):
    def setUp(self):
        self.network = hou.node('/stage').createNode('subnet', 'brief18_test')
        self.addCleanup(self.network.destroy)
        self.addCleanup(hou.setFrame, hou.frame())
        hou.setFrame(1)
        self.source = self.network.createNode('pythonscript', 'source')
        self.source.parm('python').set('''from pxr import UsdGeom
stage = hou.pwd().editableStage()
for path in ('/Product/Parent', '/Product/Parent/Child', '/Product/Parent2'):
    op = UsdGeom.Xform.Define(stage, path).AddTranslateXOp()
    op.Set(10., 1)
    op.Set(34., 25)
''')
        self.host = self.network.createNode('mmv2_motion_retime', 'retime')
        self.host.setInput(0, self.source)
        self.host.parm('outputrangemode').set(1)
        self.host.parmTuple('outputrange').deleteAllKeyframes()
        self.host.parmTuple('outputrange').set((1, 25))

    def add(self, paths=('/Product/Parent',)):
        return layers.add(self.host, selection_provider=lambda node: paths)

    def test_batch_selection_puts_all_paths_in_one_layer_and_warns_parent_child(self):
        layer = self.add(('/Product/Parent2', '/Product/Parent/Child', '/Product/Parent'))
        self.assertEqual(len(layers.nodes(self.host)), 1)
        self.assertEqual(layer.evalParm('primpattern'),
                         '/Product/Parent /Product/Parent/Child /Product/Parent2')
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertTrue(self.host.warnings())

    def test_layer_selection_skips_repeated_paths_but_allows_separate_layers(self):
        paths = ('/Product/Parent2', '/Product/Parent', '/Product/Parent2')
        with patch.object(hou, 'isUIAvailable', return_value=True), patch.object(hou, 'ui', create=True) as ui:
            first = self.add(paths)
        self.assertEqual(first.evalParm('primpattern'), '/Product/Parent /Product/Parent2')
        ui.setStatusMessage.assert_called_once_with(tr('selection_skipped', paths='/Product/Parent2'))
        second = self.add(('/Product/Parent2',))
        self.assertEqual(layers.nodes(self.host), (first, second))
        self.assertEqual(second.evalParm('primpattern'), '/Product/Parent2')

    def key(self, node, name, values):
        keys = []
        for frame, value in values:
            key = hou.Keyframe()
            key.setFrame(frame)
            key.setValue(value)
            key.setExpression('linear()', hou.exprLanguage.Hscript)
            keys.append(key)
        node.parm(name).setKeyframes(keys)

    def test_migration_clears_sampling_keys_and_is_idempotent(self):
        layer = self.add()
        untouched = self.add(('/Product/Parent2',))
        untouched.parm('sample_behavior').set('timedep')
        layer.parm('sample_behavior').set('single')
        for name in ('sample_f1', 'sample_f2', 'sample_f3'):
            self.key(layer, name, ((1, 2), (20, 9)))
        hou.undos.clear()
        layers.migrate_single_sampling(self.host)
        self.assertEqual(hou.undos.undoLabels(), ())
        self.assertEqual(layer.evalParm('sample_behavior'), 'multi')
        self.assertEqual(untouched.evalParm('sample_behavior'), 'timedep')
        self.host.parmTuple('outputrange').set((7, 31))
        for frame in (1, 10, 25):
            self.assertEqual(tuple(layer.parm('sample_f' + str(i)).evalAtFrame(frame)
                                   for i in (1, 2, 3)), (7, 31, 1))
        before = layer.asCode()
        layers.migrate_single_sampling(self.host)
        self.assertEqual(layer.asCode(), before)

    def test_panel_collection_does_not_migrate_existing_single_layer(self):
        layer = self.add()
        layer.parm('sample_behavior').set('single')
        layers.collect(self.host)
        self.assertEqual(layer.evalParm('sample_behavior'), 'single')

    def test_layered_retime_chain_preserves_animation(self):
        model.add_row(self.host, paths=('/Product/Parent',))
        layer = self.add()
        self.key(layer, 'ty', ((1, 0), (12, 4), (25, 1)))
        self.key(layer, 'ry', ((1, 0), (25, 30)))
        layer.parm('sample_behavior').set('single')
        original = []
        for frame in range(1, 26):
            hou.setFrame(frame)
            stage = self.host.stage()
            original.append(UsdGeom.Xformable(stage.GetPrimAtPath('/Product/Parent')).GetLocalTransformation(frame))
        layers.set_output_sampling(layer)
        downstream = self.network.createNode('mmv2_motion_retime', 'downstream')
        downstream.setInput(0, self.host)
        downstream.parm('outputrangemode').set(1)
        downstream.parmTuple('outputrange').deleteAllKeyframes()
        downstream.parmTuple('outputrange').set((1, 25))
        model.add_row(downstream, paths=('/Product/Parent',))
        curve = layers.add_curve(downstream, ('/Product/Parent',))
        self.key(curve, 'mmv2frame', ((1, 1), (10, 10), (15, 10), (25, 20)))
        hou.setFrame(8)
        stage = self.host.stage()
        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/Product/Parent'))
        self.assertTrue(any(op.GetAttr().GetNumTimeSamples() > 1 for op in xf.GetOrderedXformOps()))
        for frame, matrix in enumerate(original, 1):
            self.assertTrue(Gf.IsClose(xf.GetLocalTransformation(frame), matrix, 1e-5), frame)
        expected = [xf.GetLocalTransformation(curve.parm('mmv2frame').evalAtFrame(f)) for f in range(1, 26)]
        output = downstream.stage()
        actual = UsdGeom.Xformable(output.GetPrimAtPath('/Product/Parent'))
        for frame, matrix in enumerate(expected, 1):
            self.assertTrue(Gf.IsClose(actual.GetLocalTransformation(frame), matrix, 1e-5), frame)
        hou.setFrame(20)
        output = downstream.stage()
        actual = UsdGeom.Xformable(output.GetPrimAtPath('/Product/Parent'))
        for frame, matrix in enumerate(expected, 1):
            self.assertTrue(Gf.IsClose(actual.GetLocalTransformation(frame), matrix, 1e-5), frame)
        merge = self.network.createNode('mm_stage_merge')
        merge.setInput(0, self.host)
        merge.setInput(1, self.network.createNode('null'))
        merge.parm('outputrangemode').set(1)
        merge.parmTuple('outputrange').deleteAllKeyframes()
        merge.parmTuple('outputrange').set((1, 25))
        merged = UsdGeom.Xformable(merge.stage().GetPrimAtPath('/Product/Parent'))
        self.assertTrue(any(op.GetAttr().GetNumTimeSamples() > 1 for op in merged.GetOrderedXformOps()))
        for frame, matrix in enumerate(original, 1):
            self.assertTrue(Gf.IsClose(merged.GetLocalTransformation(frame), matrix, 1e-5), frame)
        self.key(layer, 'ty', ((1, 0), (12, 9), (25, 1)))
        changed = UsdGeom.Xformable(downstream.stage().GetPrimAtPath('/Product/Parent'))
        self.assertFalse(Gf.IsClose(changed.GetLocalTransformation(10), expected[9], 1e-5))

    def test_layer_sampling_matches_full_range_through_downstream_retime(self):
        reference = self.network.createNode('mmv2_motion_retime', 'reference')
        reference.setInput(0, self.source)
        reference.parm('outputrangemode').set(1)
        reference.parmTuple('outputrange').set((1, 25))
        layer = self.add()
        reference_layer = layers.add(reference, paths=('/Product/Parent',))
        for index, value in enumerate((1, 25), 1):
            parm = reference_layer.parm('sample_f' + str(index))
            parm.deleteAllKeyframes()
            parm.set(value)

        downstreams = []
        for host in (self.host, reference):
            downstream = self.network.createNode('mmv2_motion_retime')
            downstream.setInput(0, host)
            downstream.parm('outputrangemode').set(1)
            downstream.parmTuple('outputrange').set((1, 25))
            model.add_row(downstream, paths=('/Product/Parent',))
            curve = layers.add_curve(downstream, ('/Product/Parent',))
            self.key(curve, 'mmv2frame', ((1, 4), (25, 20)))
            downstreams.append(downstream)

        def values(node):
            stage = node.stage()
            self.assertIsNotNone(stage, node.errors())
            xf = UsdGeom.Xformable(stage.GetPrimAtPath('/Product/Parent'))
            return [xf.GetLocalTransformation(frame) for frame in range(1, 26)]

        def check():
            for current in (3, 18):
                hou.setFrame(current)
                for actual_node, expected_node in ((self.host, reference), tuple(downstreams)):
                    expected = values(expected_node)
                    actual = values(actual_node)
                    for frame, (left, right) in enumerate(zip(actual, expected), 1):
                        self.assertTrue(Gf.IsClose(left, right, 1e-12), (current, frame, left, right))

        for kind in ('subrange', 'static', 'cycle', 'expression'):
            with self.subTest(kind=kind):
                for item in (layer, reference_layer):
                    parm = item.parm('ty')
                    parm.deleteAllKeyframes()
                    if kind == 'static':
                        parm.set(3)
                    elif kind == 'expression':
                        parm.setExpression('$F * 0.25', hou.exprLanguage.Hscript)
                    else:
                        self.key(item, 'ty', ((7, 1), (15, 5)))
                        if kind == 'cycle':
                            parm.setKeyframeExtrapolation(True, hou.parmExtrapolate.Cycle)
                            parm.setKeyframeExtrapolation(False, hou.parmExtrapolate.Cycle)
                check()
                if kind == 'subrange':
                    for item in (layer, reference_layer):
                        self.key(item, 'ty', ((3, -2), (20, 8)))
                    check()

    def test_layer_sampling_preserves_downstream_inferred_action_range(self):
        reference = self.network.createNode('mmv2_motion_retime', 'range_reference')
        reference.setInput(0, self.source)
        reference.parm('outputrangemode').set(1)
        reference.parmTuple('outputrange').set((1, 25))
        actual_layer = self.add()
        reference_layer = layers.add(reference, paths=('/Product/Parent',))
        for item in (actual_layer, reference_layer):
            self.key(item, 'ty', ((7, 1), (15, 5)))
        for index, value in enumerate((1, 25), 1):
            parm = reference_layer.parm('sample_f' + str(index))
            parm.deleteAllKeyframes()
            parm.set(value)

        downstreams = []
        for host in (self.host, reference):
            downstream = self.network.createNode('mmv2_motion_retime')
            downstream.setInput(0, host)
            downstream.parm('outputrangemode').set(1)
            downstream.parmTuple('outputrange').set((1, 25))
            model.add_row(downstream, paths=('/Product/Parent',))
            downstream.parm('start1').set(2)
            downstream.parm('duration1').set(20)
            downstreams.append(downstream)

        for animation in ('static', 'short'):
            with self.subTest(animation=animation):
                self.source.parm('python').set('''from pxr import UsdGeom
op = UsdGeom.Xform.Define(hou.pwd().editableStage(), '/Product/Parent').AddTranslateXOp()
''' + ("op.Set(3.)" if animation == 'static' else "op.Set(3., 9); op.Set(6., 12)"))
                for current in (3, 18):
                    hou.setFrame(current)
                    matrices = []
                    for node in reversed(downstreams):
                        stage = node.stage()
                        self.assertIsNotNone(stage, node.errors())
                        xf = UsdGeom.Xformable(stage.GetPrimAtPath('/Product/Parent'))
                        matrices.append([xf.GetLocalTransformation(frame) for frame in range(1, 26)])
                    for frame, (expected, actual) in enumerate(zip(*matrices), 1):
                        self.assertTrue(Gf.IsClose(expected, actual, 1e-12),
                                        (animation, current, frame, expected, actual))

    def test_copy_paste_layer_and_curve_snapshot_and_undo(self):
        layer = self.add()
        layers.rename(layer, 'Motion')
        layer.setParms({'ty': 3.5, 'px': 4, 'rz': 12, 'xOrd': 2, 'rOrd': 3, 'xforminworldspace': 1})
        keys = []
        for frame, value, slope, accel in ((1, 3, 2, 0.4), (20, 9, -1, 0.7)):
            key = hou.Keyframe()
            key.setFrame(frame)
            key.setValue(value)
            key.setSlope(slope)
            key.setAccel(accel)
            key.setExpression('bezier()', hou.exprLanguage.Hscript)
            keys.append(key)
        layer.parm('tx').setKeyframes(keys)
        layer.bypass(True)
        snapshot = layers.copy(layer)
        layer.parm('tx').deleteAllKeyframes()
        layer.parm('tx').set(99)
        pasted = layers.paste(self.host, ('/Product/Parent2',), snapshot)
        self.assertEqual(pasted.evalParm('primpattern'), '/Product/Parent2')
        self.assertEqual(pasted.userData('mmv2_layer_name'), 'Motion 2')
        self.assertTrue(pasted.isBypassed())
        self.assertEqual([k.asCode() for k in pasted.parm('tx').keyframes()], [k.asCode() for k in keys])
        for name, value in (('ty', 3.5), ('px', 4), ('rz', 12), ('xOrd', 2), ('rOrd', 3), ('xforminworldspace', 1)):
            self.assertEqual(pasted.evalParm(name), value)
        path = pasted.path()
        hou.undos.performUndo()
        self.assertIsNone(hou.node(path))
        hou.undos.performRedo()
        self.assertEqual([k.asCode() for k in hou.node(path).parm('tx').keyframes()], [k.asCode() for k in keys])
        curve = layers.add_curve(self.host, ('/Product/Parent',))
        self.key(curve, 'mmv2frame', ((1, 7), (25, 30)))
        curve.bypass(True)
        snapshot = layers.copy(curve)
        curve.parm('mmv2frame').set(77)
        pasted = layers.paste(self.host, ('/Product/Parent2',), snapshot)
        self.assertTrue(pasted.isBypassed())
        self.assertEqual(pasted.evalParm('primpattern'), '/Product/Parent2')
        self.assertEqual([(k.frame(), k.value(), k.expression()) for k in pasted.parm('mmv2frame').keyframes()],
                         [(1, 7, 'linear()'), (25, 30, 'linear()')])
        identity = pasted.sessionId()
        hou.undos.performUndo()
        self.assertIsNone(layers.by_id(identity))
        hou.undos.performRedo()
        self.assertEqual(layers.by_id(identity).parm('mmv2frame').evalAtFrame(25), 30)

    def test_selection_creates_native_inner_chain_and_empty_selection_does_nothing(self):
        with self.assertRaises(ValueError):
            self.add(())
        self.assertEqual(layers.nodes(self.host), ())
        first = self.add(('/Product/Parent2', '/Product/Parent'))
        second = self.add(('/Product/Parent/Child',))
        self.assertEqual(layers.nodes(self.host), (first, second))
        self.assertEqual(first.parent(), self.host.node('layers'))
        self.assertEqual(first.type().name(), 'xform')
        self.assertEqual(first.evalParm('primpattern'), '/Product/Parent /Product/Parent2')
        self.assertEqual(first.input(0), self.host.node('layers/layer_break'))
        self.assertEqual(second.input(0), first)
        self.assertEqual(self.host.node('layers/layer_tail').input(0), second)
        self.assertEqual(self.host.node('layers_warning').input(0), self.host.node('layer_cache'))
        self.assertTrue(self.host.matchesCurrentDefinition())
        self.assertEqual(first.evalParmTuple('t'), (0., 0., 0.))
        self.assertEqual(first.evalParmTuple('r'), (0., 0., 0.))
        self.assertEqual(first.evalParmTuple('s'), (1., 1., 1.))
        self.assertEqual(first.evalParm('xforminworldspace'), 0)
        self.assertEqual(first.evalParm('usexformcommonapi'), 0)
        self.assertEqual(sum(n.type().name() == 'pythonscript' for n in self.host.children()), 2)
        self.assertFalse(self.host.errors())

    def test_remove_middle_toggle_and_native_undo_redo(self):
        first, middle, last = self.add(), self.add(), self.add()
        first.parm('tx').set(2.)
        middle.parm('tx').set(3.)
        last.parm('tx').set(4.)
        def x():
            stage = self.host.stage()
            self.assertIsNotNone(stage, self.host.errors())
            return UsdGeom.Xformable(stage.GetPrimAtPath('/Product/Parent')).GetLocalTransformation(1.)[3][0]
        self.assertAlmostEqual(x(), 19.)
        layers.toggle(middle)
        self.assertAlmostEqual(x(), 16.)
        hou.undos.performUndo()
        self.assertAlmostEqual(x(), 19.)
        hou.undos.performRedo()
        self.assertAlmostEqual(x(), 16.)
        layers.remove(middle)
        self.assertEqual(layers.nodes(self.host), (first, last))
        self.assertEqual(last.input(0), first)
        self.assertAlmostEqual(x(), 16.)
        hou.undos.performUndo()
        self.assertEqual(len(layers.nodes(self.host)), 3)
        hou.undos.performRedo()
        self.assertEqual(len(layers.nodes(self.host)), 2)

    def test_rename_and_reorder_undo_redo_on_locked_host(self):
        first, second = self.add(), self.add()
        hou.undos.clear()
        original = first.userData('mmv2_layer_name')
        layers.rename(first, 'Renamed')
        self.assertEqual(first.userData('mmv2_layer_name'), 'Renamed')
        hou.undos.performUndo()
        self.assertEqual(first.userData('mmv2_layer_name'), original)
        hou.undos.performRedo()
        self.assertEqual(first.userData('mmv2_layer_name'), 'Renamed')
        hou.undos.clear()
        subnet = self.host.node('layers')
        with hou.undos.group('Reorder layers'):
            second.setInput(0, subnet.node('layer_break'))
            first.setInput(0, second)
            subnet.node('layer_tail').setInput(0, first)
        self.assertTrue(self.host.matchesCurrentDefinition())
        self.assertEqual(layers.nodes(self.host), (second, first))
        hou.undos.performUndo()
        self.assertEqual(layers.nodes(self.host), (first, second))
        hou.undos.performRedo()
        self.assertEqual(layers.nodes(self.host), (second, first))
        duplicate, = hou.copyNodesTo((self.host,), self.network)
        self.assertEqual([node.name() for node in layers.nodes(duplicate)], [second.name(), first.name()])
        self.assertEqual(layers.nodes(duplicate)[1].userData('mmv2_layer_name'), 'Renamed')
        duplicate.destroy()
        with tempfile.TemporaryDirectory(prefix='mmv2-layer-reorder-') as directory:
            hip = str(Path(directory) / 'reordered.hip')
            original_hip = hou.hipFile.name()
            try:
                hou.hipFile.save(hip, save_to_recent_files=False)
            finally:
                hou.hipFile.setName(original_hip)
            code = f'''import hou
from motion_mixer_v2 import layers
hou.hipFile.load({hip!r}, suppress_save_prompt=True)
host = hou.node({self.host.path()!r})
assert host.matchesCurrentDefinition()
nodes = layers.nodes(host)
assert [node.name() for node in nodes] == {[second.name(), first.name()]!r}
assert nodes[1].userData('mmv2_layer_name') == 'Renamed'
'''
            result = subprocess.run([str(Path(hou.getenv('HFS')) / 'bin/hython'), '-c', code],
                                    env=os.environ.copy(), text=True, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pure_offset_channels_keep_keys_when_renamed_and_retimed(self):
        model.add_row(self.host, paths=('/Product/Parent',))
        node = self.add()
        self.key(node, 'tx', ((1, 2.), (25, 5.)))
        self.key(node, 'ry', ((1, 3.), (25, 9.)))
        expected = {name: [(key.frame(), key.value()) for key in node.parm(name).keyframes()]
                    for name in ('tx', 'ry')}
        node_id, path = node.sessionId(), node.path()
        description = node.evalParm('xformdescription')
        layers.rename(node, '镜头偏移')
        layers.select(node)
        self.host.parm('start1').set(9)
        self.assertEqual(node.sessionId(), node_id)
        self.assertEqual(node.path(), path)
        self.assertEqual(node.evalParm('xformdescription'), description)
        self.assertIn(node, hou.selectedNodes())
        for name in ('tx', 'ry'):
            self.assertTrue(node.parm(name).isScoped())
            self.assertEqual([(key.frame(), key.value()) for key in node.parm(name).keyframes()], expected[name])
        self.assertEqual(node.parm('tx').evalAtFrame(1), 2.)
        self.assertEqual(model.collect(self.host)[0].layers[0].name, '镜头偏移')
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertFalse(self.host.errors())

    def test_parent_child_warning_on_panel_snapshot_and_host_clears_on_target_edit(self):
        node = self.add(('/Product/Parent', '/Product/Parent/Child', '/Product/Parent2'))
        section = model.collect(self.host)[0]
        self.assertEqual(len(section.layers[0].warnings), 1)
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        warning = '\n'.join(self.host.warnings())
        self.assertIn('/Product/Parent', warning)
        self.assertIn('/Product/Parent/Child', warning)
        self.assertFalse(self.host.errors())
        node.parm('primpattern').set('/Product/Parent /Product/Parent2')
        self.assertEqual(layers.collect(self.host)[0].warnings, ())
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertFalse(self.host.warnings())
        node.parm('primpattern').set('/Product/Parent /Product/Parent/Child')
        self.assertTrue(layers.collect(self.host)[0].warnings)
        layers.remove(node)
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertFalse(self.host.warnings())

    def test_missing_warning_node_rejects_add_without_partial_layer(self):
        host = self.host
        class MissingWarning:
            def __getattr__(self, name):
                return getattr(host, name)
            def node(self, name):
                return None if name == 'layers_warning' else host.node(name)
        outdated = MissingWarning()
        children = self.host.children()
        for language in ('en', 'zh'):
            with self.subTest(language=language), patch.dict(os.environ, MOTION_MIXER_V2_LANG=language):
                with self.assertRaises(ValueError) as error:
                    layers.add(outdated, ('/Product/Parent',))
                self.assertEqual(str(error.exception), tr('layers_host_outdated'))
                self.assertEqual(self.host.children(), children)
                with self.assertRaises(ValueError):
                    layers.update_warning(outdated)

    def test_restored_layers_update_warning_after_target_edit(self):
        node = self.add()
        path = node.path()
        layers.remove(node)
        hou.undos.performUndo()
        restored = hou.node(path)
        restored.parm('primpattern').set('/Product/Parent /Product/Parent/Child')
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertIn('/Product/Parent/Child', '\n'.join(self.host.warnings()))
        restored.parm('primpattern').set('/Product/Parent')
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertFalse(self.host.warnings())
        added = self.add()
        path = added.path()
        hou.undos.performUndo()
        hou.undos.performRedo()
        restored = hou.node(path)
        restored.parm('primpattern').set('/Product/Parent /Product/Parent/Child')
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertIn('/Product/Parent/Child', '\n'.join(self.host.warnings()))

    def test_warning_preserves_layer_name_as_literal_houdini_text(self):
        node = self.add(('/Product/Parent', '/Product/Parent/Child'))
        name = r'offset\$HIP`missing_function_review9()`'
        layers.rename(node, name)
        self.assertIn(name, self.host.node('layers_warning').evalParm('errormsg1'))
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertFalse(self.host.errors())
        self.assertIn(name, '\n'.join(self.host.warnings()))

    def test_bypass_clears_warning_and_undo_redo_restore_warning_state(self):
        node = self.add(('/Product/Parent', '/Product/Parent/Child'))
        self.assertTrue(layers.collect(self.host)[0].warnings)
        layers.toggle(node)
        self.assertEqual(layers.collect(self.host)[0].warnings, ())
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertFalse(self.host.warnings())
        hou.undos.performUndo()
        self.assertTrue(layers.collect(self.host)[0].warnings)
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertTrue(self.host.warnings())
        hou.undos.performRedo()
        self.assertEqual(layers.collect(self.host)[0].warnings, ())
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        self.assertFalse(self.host.warnings())

    def test_warning_expands_patterns_and_detects_root_ancestor(self):
        node = self.add()
        for pattern, parent, child in (
                ('/Product/** /Product/Parent/Child', '/Product/Parent', '/Product/Parent/Child'),
                ('/ /Product/Parent', '/', '/Product/Parent')):
            with self.subTest(pattern=pattern):
                node.parm('primpattern').set(pattern)
                expected = tr('layer_double_transform', name=node.name(), parent=parent, child=child)
                self.assertIn(expected, layers.collect(self.host)[0].warnings)
                self.assertIsNotNone(self.host.stage(), self.host.errors())
                self.assertFalse(self.host.errors())
                self.assertIn(expected, '\n'.join(self.host.warnings()))

    def test_native_layer_edits_and_playback_add_no_python_cook(self):
        node = self.add()
        self.assertIsNotNone(self.host.stage(), self.host.errors())
        with patch.object(lop, 'cook_retime', wraps=lop.cook_retime) as cook:
            node.parm('tx').set(3.)
            self.assertIsNotNone(self.host.stage(), self.host.errors())
            for frame in (2, 7, 13, 25):
                hou.setFrame(frame)
                self.assertIsNotNone(self.host.stage(), self.host.errors())
            self.assertEqual(cook.call_count, 0)

    def test_save_reload_in_fresh_hython_preserves_layers_and_keys(self):
        node = self.add()
        self.key(node, 'tx', ((1, 2.), (25, 5.)))
        self.key(node, 'ry', ((1, 3.), (25, 9.)))
        layers.rename(node, 'saved offset')
        layers.toggle(node)
        node.parm('sample_behavior').set('single')
        self.key(node, 'sample_f1', ((1, 3), (20, 15)))
        self.assertEqual(node.evalParm('sample_behavior'), 'single')
        self.assertEqual(len(node.parm('sample_f1').keyframes()), 2)
        original = hou.hipFile.name()
        with tempfile.TemporaryDirectory(prefix='brief18-') as directory:
            hip = Path(directory) / 'layers.hiplc'
            self.host.destroyUserData('mmv2_schema')
            try:
                hou.hipFile.save(str(hip), save_to_recent_files=False)
            finally:
                hou.hipFile.setName(original)
            code = f'''import hou
from motion_mixer_v2 import layers
hou.hipFile.load({str(hip)!r}, suppress_save_prompt=True)
host = hou.node({self.host.path()!r})
node, = layers.nodes(host)
assert node.userData('mmv2_layer_name') == 'saved offset'
assert node.isBypassed()
assert node.evalParm('sample_behavior') == 'multi'
assert node.evalParm('sample_f1') == 1
assert node.evalParm('sample_f2') == 25
assert node.evalParm('primpattern') == '/Product/Parent'
assert node.input(0) == host.node('layers/layer_break')
for name, expected in (('tx', [(1., 2.), (25., 5.)]), ('ry', [(1., 3.), (25., 9.)])):
    assert [(k.frame(), k.value()) for k in node.parm(name).keyframes()] == expected
layers.toggle(node)
node.parm('primpattern').set('/Product/Parent /Product/Parent/Child')
assert layers.collect(host)[0].warnings
assert host.stage() is not None, host.errors()
assert '/Product/Parent/Child' in '\\n'.join(host.warnings()), host.warnings()
print('BRIEF18 fresh reload passed')
'''
            result = subprocess.run([str(Path(hou.expandString('$HFS')) / 'bin/hython'), '-c', code],
                                    env=os.environ.copy(), text=True, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('BRIEF18 fresh reload passed', result.stdout)

    def test_keyframes_ignore_internal_channels_and_include_time_curve(self):
        layer = self.add()
        self.key(layer, 'sample_f1', ((0, 1),))
        self.key(layer, 'ty', ((3, 1), (15, 2)))
        self.key(layer, 'tz', ((15, 2), (30, 3)))
        self.key(layer, 'px', ((22, 3),))
        self.assertEqual(layers.keyframes(layer, 'offset'), (3, 15, 22, 30))
        curve = layers.add_curve(self.host, ('/Product/Parent',))
        self.key(curve, 'mmv2frame', ((3, 1), (15, 2), (30, 3)))
        self.assertEqual(layers.keyframes(curve, 'curve'), (1, 3, 15, 25, 30))

    def test_key_ranges_use_segments_and_output_range(self):
        intervals = ((1, 5), (10, 20))
        self.assertTrue(layers.key_in_range(5, intervals, (0, 15)))
        self.assertFalse(layers.key_in_range(7, intervals, (0, 15)))
        self.assertFalse(layers.key_in_range(20, intervals, (0, 15)))
        self.assertTrue(layers.key_in_range(12, (), (0, 15)))
        from motion_mixer_v2.retime import Segment
        row = model.Row(('/A',), 0, 5, index=1, target='/A')
        duplicate = model.Row(('/A',), 10, 20, index=2, target='/A',
                                  segments=(Segment(10, 5, 0, .5), Segment(20, 5, .5, 1)))
        section = model.Section('s', '/s', False, (), (), (row, duplicate), 1)
        layer = layers.Layer('l', '/l', 2, ('/A',), False, ())
        self.assertEqual(model.layer_intervals(section, layer), ((10, 15), (20, 25)))
        self.assertFalse(layers.key_in_range(17, model.layer_intervals(section, layer), (0, 30)))

    def test_panel_key_cache_tracks_edits_and_double_click(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        self.__class__.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.host.parm('rows').set(1)
        self.host.parm('target1').set('/Product/Parent')
        self.host.parm('start1').set(1)
        self.host.parm('duration1').set(10)
        layer = self.add()
        self.key(layer, 'ty', ((3, 1), (15, 2)))
        curve = layers.add_curve(self.host, ('/Product/Parent',))
        panel = TimelinePanel(root=self.host)
        self.addCleanup(panel.dispose)
        self.addCleanup(panel.close)
        panel.resize(900, 400)
        panel.show()
        self.app.processEvents()
        self.assertEqual(panel._layer_keys[layer.sessionId()], (3, 15))
        self.key(layer, 'tz', ((7, 3),))
        for _ in range(4):
            self.app.processEvents()
        self.assertEqual(panel._layer_keys[layer.sessionId()], (3, 7, 15))
        self.assertEqual(panel._layer_ranges[layer.sessionId()], (((1, 11),), (1, 25)))
        curve_ranges = panel._layer_ranges[curve.sessionId()]
        self.assertTrue(layers.key_in_range(25, *curve_ranges))
        self.assertFalse(layers.key_in_range(26, *curve_ranges))
        self.assertFalse(layers.key_in_range(15, *panel._layer_ranges[layer.sessionId()]))
        entry = next(entry for entry in panel._layout()[0] if entry[0] == 'layer')
        _, first, scale, _ = panel._layout()
        x = round(panel._label_width + (7 - first) * scale)
        QtTest.QTest.mouseDClick(panel, QtCore.Qt.MouseButton.LeftButton,
                                 pos=QtCore.QPoint(x, round(entry[1].center().y())))
        self.assertAlmostEqual(hou.frame(), 7)
        panel.deactivate()
        self.key(layer, 'tz', ((9, 4),))
        panel.activate()
        self.assertEqual(panel._layer_keys[layer.sessionId()], (3, 7, 9, 15))

    def test_panel_click_routes_to_inner_node_and_observes_native_changes(self):
        from PySide6 import QtCore, QtTest, QtWidgets
        from motion_mixer_v2.timeline_panel import TimelinePanel
        self.__class__.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        node = self.add()
        panel = TimelinePanel(root=self.host)
        self.addCleanup(panel.dispose)
        self.addCleanup(panel.close)
        panel.resize(900, 400)
        panel.show()
        self.app.processEvents()
        entry = next(entry for entry in panel._layout()[0] if entry[0] == 'layer')
        with patch.object(layers, 'select', wraps=layers.select) as select:
            QtTest.QTest.mouseClick(panel, QtCore.Qt.MouseButton.LeftButton,
                                   pos=QtCore.QPoint(80, int(entry[1].center().y())))
            select.assert_called_once_with(node)
        layers.rename(node, 'renamed')
        node.bypass(True)
        self.app.processEvents()
        panel.refresh()
        value = panel._display.sections[0].layers[0]
        self.assertEqual(value.name, 'renamed')
        self.assertTrue(value.bypassed)
        self.assertTrue(any(registered == node for registered, events in panel._registrations))


if __name__ == '__main__':
    unittest.main(failfast=True)
