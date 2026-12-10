"""Compare a converted copy before replacing an unlocked retime instance."""
import math
from uuid import uuid4

from pxr import Gf, Sdf

from . import layers
from .output_range import effective_range


def _value(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Gf.Matrix4d):
        return tuple(tuple(row) for row in value)
    if isinstance(value, Sdf.ValueBlock):
        return ('Sdf.ValueBlock',)
    if isinstance(value, (Gf.Quatd, Gf.Quatf, Gf.Quath)):
        return (_value(value.GetReal()), _value(value.GetImaginary()))
    return tuple(_value(item) for item in value)


def _capture(node):
    import hou
    from pxr import UsdGeom

    stage = node.stage()
    if stage is None or node.errors():
        raise ValueError(f'{node.path()}: ' + '\n'.join(node.errors()))
    first, last = effective_range(node, stage)
    rate = stage.GetTimeCodesPerSecond() / hou.fps()
    prims = {}
    for prim in stage.Traverse():
        xform = UsdGeom.Xformable(prim)
        if not xform:
            continue
        attrs = {}
        for attr in prim.GetAttributes():
            if attr.GetName().startswith('xformOp:'):
                attrs[attr.GetName()] = (str(attr.GetTypeName()), _value(attr.Get()),
                    tuple((time, _value(attr.Get(time))) for time in attr.GetTimeSamples()))
        matrices = tuple((_value(xform.GetLocalTransformation(frame * rate)),
                          _value(xform.ComputeLocalToWorldTransform(frame * rate)))
                         for frame in range(math.ceil(first), math.floor(last) + 1))
        prims[str(prim.GetPath())] = (tuple(xform.GetXformOpOrderAttr().Get() or ()), attrs, matrices)
    return (stage.GetTimeCodesPerSecond(), first, last, prims)


def _mismatch(old, new):
    if old[:3] != new[:3]:
        return 'time range or rate'
    if old[3].keys() != new[3].keys():
        return 'prim paths'
    for path, (order, attrs, matrices) in old[3].items():
        new_order, new_attrs, new_matrices = new[3][path]
        if order != new_order or attrs != new_attrs:
            return path + ' authored transform samples'
        if len(matrices) != len(new_matrices):
            return path + ' matrix frame count'
        for frame, (pair, new_pair) in enumerate(zip(matrices, new_matrices), math.ceil(old[1])):
            for matrix, new_matrix in zip(pair, new_pair):
                for row, new_row in zip(matrix, new_matrix):
                    if any(not math.isclose(a, b, rel_tol=0, abs_tol=1e-12)
                           for a, b in zip(row, new_row)):
                        return f'{path} matrix at frame {frame}'
    return None


def _legacy_layers(host):
    output = host.node('layer_tail') or host.node('layers_warning')
    node = output.input(0)
    result = []
    while node is not None and node != host.node('retime'):
        if layers.kind_of(node) in ('offset', 'curve'):
            result.append(node)
        node = node.input(0)
    return tuple(reversed(result))


def _relative_expression(layer, old_paths):
    import hou
    for parm in layer.parms():
        for key in parm.keyframes():
            if not key.isExpressionSet():
                continue
            expression = key.expression()
            if parm.name() in ('sample_f1', 'sample_f2') and 'effective_range(hou.pwd().parent())' in expression:
                continue
            if '../' in expression or 'hou.pwd()' in expression or any(path in expression for path in old_paths):
                return f'{layer.path()}/{parm.name()}: {expression}'
        if parm.parmTemplate().type() == hou.parmTemplateType.String and not parm.keyframes():
            raw = parm.unexpandedString()
            if '`' in raw and ('../' in raw or 'hou.pwd()' in raw or any(path in raw for path in old_paths)):
                return f'{layer.path()}/{parm.name()}: {raw}'
    return None


def _replace(host):
    import hou

    old = _legacy_layers(host)
    curves = tuple(node for node in old if layers.kind_of(node) == 'curve')
    curve_data = []
    for node in curves:
        parm = node.parm('mmv2frame')
        keys = parm.keyframes()
        extrapolation = tuple(parm.keyframeExtrapolation(side) for side in (True, False)) if keys else ()
        curve_data.append((node.userData('mmv2_layer_name') or node.name(), node.evalParm('primpattern'),
                           node.isBypassed(), keys, parm.eval(), extrapolation))
    scratch = host.parent().createNode('subnet', 'mmv2_conversion_scratch')
    try:
        saved = scratch.copyItems(old) if old else ()
        saved_offsets = tuple(node for node in saved if layers.kind_of(node) == 'offset')
        host.matchCurrentDefinition()
        editable = host.node('layers')
        copied = editable.copyItems(saved_offsets) if saved_offsets else ()
        previous = editable.node('layer_break')
        for node in copied:
            node.setInput(0, previous)
            for name in ('sample_f1', 'sample_f2'):
                parm = node.parm(name)
                keys = parm.keyframes()
                if len(keys) == 1 and keys[0].isExpressionSet():
                    expression = keys[0].expression()
                    if 'effective_range(hou.pwd().parent())' in expression:
                        keys[0].setExpression(expression.replace('hou.pwd().parent()', 'hou.pwd().parent().parent()'),
                                              hou.exprLanguage.Python)
                        parm.setKeyframe(keys[0])
            previous = node
        editable.node('layer_tail').setInput(0, previous)
        host.parm('curves').set(len(curve_data))
        for index, (name, pattern, bypass, keys, value, extrapolation) in enumerate(curve_data, 1):
            host.setParms({f'curveid{index}': uuid4().hex, f'curvename{index}': name,
                           f'curvepattern{index}': pattern, f'curvebypass{index}': bypass})
            parm = host.parm(f'mmv2frame{index}')
            if keys:
                parm.setKeyframes(keys)
                for side, mode in zip((True, False), extrapolation):
                    parm.setKeyframeExtrapolation(side, mode)
            else:
                parm.set(value)
        layers.watch(host)
        layers.update_warning(host)
    except Exception:
        scratch.setName('mmv2_conversion_backup_' + host.name(), unique_name=True)
        _warn(host, 'Motion Mixer conversion failed; backup: ' + scratch.path())
        raise
    scratch.destroy()


def _warn(host, message):
    warning = host.node('layers_warning')
    if warning is not None:
        warning.parm('errormsg1').set(message.replace('\\', '\\\\').replace('$', '\\$').replace('`', '\\`'))


def _upgrade_legacy(host):
    from . import migrations
    version = int(host.userData('mmv2_schema') or 0)
    if version < 1:
        migrations._output_range(host)
    if version < 2:
        migrations._layer_sampling(host)
    if version < 4 and host.node('layer_cache') is None:
        offsets = layers.nodes(host)
        warning = host.node('layers_warning')
        tail = warning.input(0)
        source = offsets[0].input(0) if offsets else tail
        layer_break = host.createNode('layerbreak', 'layer_break')
        layer_break.setInput(0, source)
        if offsets:
            offsets[0].setInput(0, layer_break)
        layer_tail = host.createNode('null', 'layer_tail')
        layer_tail.setInput(0, tail if offsets else layer_break)
        cache = host.createNode('pythonscript', 'layer_cache')
        cache.setInput(0, source)
        cache.parm('python').set('from motion_mixer_v2.layer_cache import cook\ncook(hou.pwd())')
        warning.setInput(0, cache)


def convert(host):
    import hou
    from . import migrations

    known = {'output0', 'retime', 'layer_break', 'layer_tail', 'layer_cache', 'layers_warning'}
    chain = set(_legacy_layers(host))
    extras = [node.path() for node in host.children() if node not in chain and node.name() not in known]
    if extras:
        _warn(host, 'Motion Mixer conversion skipped: unrecognized internal nodes ' + ', '.join(extras))
        return False
    from .rows import LAYER_TYPES, STAGE_TYPES
    mixers = [node for node in hou.node('/').allSubChildren()
              if isinstance(node, hou.LopNode)
              and node.type().name() in LAYER_TYPES + STAGE_TYPES]
    if host not in mixers:
        mixers.append(host)
    connections = tuple((connection.outputNode(), connection.inputIndex(), connection.outputIndex())
                        for connection in host.outputConnections())
    migrations._copy_in_progress = True
    try:
        candidate, = hou.copyNodesTo((host,), host.parent())
    finally:
        migrations._copy_in_progress = False
    try:
        _upgrade_legacy(candidate)
        old_paths = tuple(node.path() for node in host.children()) + tuple(node.path() for node in candidate.children())
        for layer in _legacy_layers(candidate):
            if layers.kind_of(layer) == 'offset':
                issue = _relative_expression(layer, old_paths)
                if issue:
                    _warn(host, 'Motion Mixer conversion skipped: node reference ' + issue)
                    return False
        try:
            for downstream, input_index, output_index in connections:
                downstream.setInput(input_index, candidate, output_index)
            before = {node: _capture(candidate if node == host else node) for node in mixers}
            if host not in before:
                raise ValueError(f'{host.path()}: host was not captured')
            _replace(candidate)
            issue = next((f'{node.path()}: {difference}' for node in mixers
                          if (difference := _mismatch(before[node], _capture(candidate if node == host else node)))), None)
        finally:
            for downstream, input_index, output_index in connections:
                downstream.setInput(input_index, host, output_index)
        if issue:
            _warn(host, 'Motion Mixer conversion mismatch: ' + issue)
            return False
    except (hou.Error, ValueError) as error:
        _warn(host, 'Motion Mixer conversion failed: ' + str(error))
        return False
    finally:
        candidate.destroy()
    _upgrade_legacy(host)
    _replace(host)
    print('Motion Mixer converted', host.path())
    return True
