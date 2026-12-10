from dataclasses import dataclass
from uuid import uuid4

from .strings import tr
from .timeline_model import selection_target

LayerId = int | tuple[str, int, str]


@dataclass(frozen=True)
class Layer:
    name: str
    path: str
    node_id: LayerId
    paths: tuple[str, ...]
    bypassed: bool
    warnings: tuple[str, ...]
    kind: str = 'offset'


KINDS = {
    'offset': {'type': 'xform', 'tag': 'mmv2_layer', 'parms': ('t', 'r', 's')},
    'curve': {'type': 'null', 'tag': 'mmv2_timecurve', 'parms': ('mmv2frame',)},
}


@dataclass(frozen=True)
class Curve:
    host: object
    id: str

    def index(self):
        return next(i for i in range(1, self.host.evalParm('curves') + 1)
                    if self.host.evalParm(f'curveid{i}') == self.id)

    def sessionId(self):
        return ('curve', self.host.sessionId(), self.id)

    def parent(self):
        return self.host

    def parm(self, name):
        field = {'primpattern': 'curvepattern', 'mmv2frame': 'mmv2frame'}[name]
        return self.host.parm(f'{field}{self.index()}')

    def parmTuple(self, name):
        return self.parm(name).tuple()

    def evalParm(self, name):
        return self.parm(name).eval()

    def userData(self, name):
        if name == 'mmv2_timecurve':
            return '1'
        if name == 'mmv2_layer_name':
            return self.host.parm(f'curvename{self.index()}').unexpandedString()
        return None

    def setUserData(self, name, value):
        if name == 'mmv2_layer_name':
            self.host.parm(f'curvename{self.index()}').set(value)

    def name(self):
        return self.userData('mmv2_layer_name')

    def path(self):
        return self.host.path() + '/curves/' + self.id

    def isBypassed(self):
        return bool(self.host.evalParm(f'curvebypass{self.index()}'))

    def bypass(self, value):
        self.host.parm(f'curvebypass{self.index()}').set(value)


def by_id(identity):
    import hou
    if isinstance(identity, tuple):
        _, host_id, curve_id = identity
        host = hou.nodeBySessionId(host_id)
        if host is None or host.parm('curves') is None:
            return None
        if any(host.evalParm(f'curveid{i}') == curve_id for i in range(1, host.evalParm('curves') + 1)):
            return Curve(host, curve_id)
        return None
    return hou.nodeBySessionId(identity)


def user_parms(node, kind):
    return (node.parm('mmv2frame'),) if kind == 'curve' else tuple(
        parm for parm in node.parms()
        if not parm.name().startswith('sample_f')
        and parm.name() not in ('primpattern', 'xformdescription', 'xforminworldspace'))


def keyframes(node, kind):
    """Return the union of user-authored key times on a layer."""
    return tuple(sorted({key.frame() for parm in user_parms(node, kind) for key in parm.keyframes()}))


def selected_keyframes(selection):
    import hou
    result = {}
    for node_id, frame in selection:
        node = by_id(node_id)
        if node is None:
            continue
        for parm in user_parms(node, kind_of(node)):
            keys = [key for key in parm.keyframes() if key.frame() == frame]
            if keys:
                result.setdefault(parm, []).extend(keys)
    return result


def collision_deltas(selection):
    forbidden = set()
    for parm, keys in selected_keyframes(selection).items():
        selected = {key.frame() for key in keys}
        forbidden.update(other.frame() - frame for other in parm.keyframes()
                         if other.frame() not in selected for frame in selected)
    return forbidden


def available_delta(delta, forbidden):
    while delta and delta in forbidden:
        delta -= 1 if delta > 0 else -1
    return delta


def move_keyframes(selection, delta):
    import hou
    delta = available_delta(delta, collision_deltas(selection))
    if not delta:
        return 0
    selected = selected_keyframes(selection)
    with hou.undos.group('Move layer keyframes'):
        for parm, keys in selected.items():
            for key in keys:
                parm.deleteKeyframeAtFrame(key.frame())
            for key in keys:
                key.setFrame(key.frame() + delta)
            parm.setKeyframes(keys)
    return delta


def add_keyframe(node, kind, frame):
    import hou
    parms = user_parms(node, kind)
    values = [(parm, parm.evalAtFrame(frame)) for parm in parms if kind == 'curve' or parm.keyframes()]
    with hou.undos.group('Add layer keyframe'):
        for parm, value in values:
            if isinstance(value, str):
                key = hou.StringKeyframe()
                key.setExpression(repr(value), hou.exprLanguage.Python)
            else:
                key = hou.Keyframe()
                key.setValue(value)
            key.setFrame(frame)
            parm.setKeyframe(key)


def delete_keyframes(selection):
    import hou
    selected = selected_keyframes(selection)
    with hou.undos.group('Delete layer keyframes'):
        for parm, keys in selected.items():
            for key in keys:
                parm.deleteKeyframeAtFrame(key.frame())


def key_in_range(frame, intervals, output_range):
    return (output_range[0] <= frame <= output_range[1] and
            (not intervals or any(start <= frame <= end for start, end in intervals)))


def kind_of(node):
    return next((kind for kind, spec in KINDS.items() if node.userData(spec['tag']) == '1'), None)


def _nodes(host, kind):
    result = []
    output = host.node('layers/layer_tail') or host.node('layer_tail') or host.node('output0')
    node = output.input(0)
    while node is not None and node != host.node('retime'):
        if node.type().name() == KINDS[kind]['type'] and kind_of(node) == kind:
            result.append(node)
        node = node.input(0)
    return tuple(reversed(result))


def nodes(host):
    return _nodes(host, 'offset')


def curve_nodes(host):
    if host.node('layers') is None:
        return _nodes(host, 'curve')
    return tuple(Curve(host, host.evalParm(f'curveid{i}'))
                 for i in range(1, host.evalParm('curves') + 1))


def parent_child_pairs(paths):
    from pxr import Sdf
    paths = tuple(Sdf.Path(path) for path in paths)
    return tuple((str(parent), str(child)) for parent in paths for child in paths
                 if child != parent and child.HasPrefix(parent))


def collect(host):
    import hou
    result = []
    layer_nodes = nodes(host)
    source = host.input(0)
    stage = None
    for node in layer_nodes:
        name = node.userData('mmv2_layer_name') or node.name()
        pattern = node.evalParm('primpattern')
        paths = tuple(pattern.split())
        pairs = ()
        if not node.isBypassed():
            if stage is None and source is not None:
                stage = source.stage()
            resolved = hou.LopSelectionRule(pattern).expandedPaths(stage=stage) if stage is not None else ()
            pairs = parent_child_pairs(resolved)
        warnings = tuple(tr('layer_double_transform', name=name, parent=parent, child=child)
                         for parent, child in pairs)
        result.append(Layer(name, node.path(), node.sessionId(), paths, node.isBypassed(), warnings))
    for node in curve_nodes(host):
        result.append(Layer(node.userData('mmv2_layer_name') or node.name(), node.path(),
                            node.sessionId(), tuple(node.evalParm('primpattern').split()),
                            node.isBypassed(), (), 'curve'))
    return tuple(result)


def update_warning(host):
    warning = host.node('layers_warning')
    if warning is None:
        raise ValueError(tr('layers_host_outdated'))
    message = '\n'.join(message for layer in collect(host) for message in layer.warnings)
    host.parm('mmv2_layer_warning').set(message.replace('\\', '\\\\').replace('$', '\\$').replace('`', '\\`'))


def _host(node):
    from .rows import LAYER_TYPES
    parent = node.parent()
    return (parent.parent() if parent.name() == 'layers' and
            parent.parent().type().name() in LAYER_TYPES else parent)


def _require_converted(host):
    if host.node('layers') is None:
        raise ValueError(tr('layers_conversion_pending'))


def _pattern_changed(node, **kwargs):
    update_warning(_host(node))


def _layer_event(node, **kwargs):
    host = _host(node)
    update_warning(host)
    cache = host.node('layer_cache')
    if cache is not None:
        cache.invalidateOutput()


def _layer_rewired(node, **kwargs):
    cache = _host(node).node('layer_cache')
    if cache is not None:
        cache.invalidateOutput()


def _watch_child(node):
    import hou
    if node.type().name() == 'xform' and node.cachedUserData('mmv2_layer_watch') is None:
        node.addParmCallback(_pattern_changed, ('primpattern',))
        node.addEventCallback((hou.nodeEventType.FlagChanged,), _layer_event)
        node.addEventCallback((hou.nodeEventType.InputRewired,), _layer_rewired)
        node.setCachedUserData('mmv2_layer_watch', True)
    elif node.name() == 'layer_tail' and node.cachedUserData('mmv2_layer_watch') is None:
        node.addEventCallback((hou.nodeEventType.InputRewired,), _layer_rewired)
        node.setCachedUserData('mmv2_layer_watch', True)


def _child_created(child_node, **kwargs):
    _watch_child(child_node)


def watch(host):
    import hou
    network = host.node('layers') or host
    if network.cachedUserData('mmv2_children_watch') is None:
        network.addEventCallback((hou.nodeEventType.ChildCreated,), _child_created)
        network.setCachedUserData('mmv2_children_watch', True)
    for node in network.children():
        _watch_child(node)


def set_output_sampling(node):
    import hou
    for name in ('sample_f1', 'sample_f2', 'sample_f3'):
        node.parm(name).deleteAllKeyframes()
    node.parm('sample_behavior').set('multi')
    parent = 'hou.pwd().parent().parent()' if node.parent() != _host(node) else 'hou.pwd().parent()'
    for index, name in enumerate(('sample_f1', 'sample_f2')):
        node.parm(name).setExpression(
            "__import__('motion_mixer_v2.output_range', fromlist=['effective_range']).effective_range(%s)[%d]" % (parent, index),
            hou.exprLanguage.Python)
    node.parm('sample_f3').set(1)


def migrate_single_sampling(host):
    import hou
    with hou.undos.disabler():
        for node in nodes(host):
            if node.evalParm('sample_behavior') == 'single':
                set_output_sampling(node)
            elif all(len(node.parm(name).keyframes()) == 1 and
                     node.parm(name).expression() == expression
                     for name, expression in (('sample_f1', 'ch("../outputrangex")'),
                                              ('sample_f2', 'ch("../outputrangey")'))):
                set_output_sampling(node)


def _resolve_layer_target(host, paths=None, selection_provider=None, pattern=None):
    import hou
    from pxr import Sdf
    if pattern is not None and pattern.strip():
        source = host.input(0)
        if source is None:
            raise ValueError(tr('no_input'))
        stage = source.stage()
        if stage is None:
            raise ValueError('\n'.join(source.errors()) or tr('no_stage'))
        matched = tuple(str(p) for p in hou.LopSelectionRule(pattern).expandedPaths(stage=stage)
                        if p != Sdf.Path.absoluteRootPath)
        if not matched:
            raise ValueError(tr('missing_paths', paths=pattern.strip()))
        return pattern.strip(), matched
    target = selection_target(host, paths, selection_provider)
    return target, tuple(target.split())


def _prim_static_pivot(host, prim_path):
    from pxr import UsdGeom
    source = host.input(0)
    stage = source.stage() if source is not None else None
    if stage is None:
        return None
    prim = stage.GetPrimAtPath(prim_path)
    if not prim or not prim.IsValid():
        return None
    for op in UsdGeom.Xformable(prim).GetOrderedXformOps():
        if op.GetOpName() == 'xformOp:translate:pivot' and not op.IsInverseOp():
            if op.GetAttr().GetNumTimeSamples() == 0:
                val = op.Get()
                if val is not None and any(abs(float(c)) > 1e-9 for c in val):
                    return tuple(float(c) for c in val)
    return None


def add(host, paths=None, selection_provider=None, *, pattern=None):
    import hou
    from .migrations import migrate
    migrate(host)
    _require_converted(host)
    warning = host.node('layers_warning')
    if warning is None:
        raise ValueError(tr('layers_host_outdated'))
    network = host.node('layers')
    endpoint = network.node('layer_tail')
    target, matched = _resolve_layer_target(host, paths, selection_provider, pattern=pattern)
    if not target:
        raise ValueError(tr('no_selection'))
    pivot = _prim_static_pivot(host, matched[0]) if len(matched) == 1 else None
    with hou.undos.group(tr('new_layer')):
        node = network.createNode('xform', 'layer')
        node.setUserData('mmv2_layer', '1')
        node.setUserData('mmv2_layer_name', node.name())
        node.parm('primpattern').set(target)
        node.parm('xformdescription').set(node.name())
        node.parm('xforminworldspace').set(False)
        node.parm('usexformcommonapi').set(False)
        if pivot is not None:
            node.parmTuple('p').set(pivot)
        set_output_sampling(node)
        node.setInput(0, endpoint.input(0))
        endpoint.setInput(0, node)
        watch(host)
        update_warning(host)
        node.moveToGoodPosition()
    return node


def add_curve(host, paths=None, selection_provider=None, *, pattern=None):
    import hou
    from .migrations import migrate
    migrate(host)
    _require_converted(host)
    target, _ = _resolve_layer_target(host, paths, selection_provider, pattern=pattern)
    if not target:
        raise ValueError(tr('no_selection'))
    with hou.undos.group(tr('new_curve')):
        index = host.evalParm('curves') + 1
        host.parm('curves').insertMultiParmInstance(index - 1)
        identity = uuid4().hex
        host.parm(f'curveid{index}').set(identity)
        node = Curve(host, identity)
        node.setUserData('mmv2_layer_name', f'timecurve{index}')
        node.parm('primpattern').set(target)
        from .output_range import effective_range
        first, last = effective_range(host)
        keys = []
        for frame in dict.fromkeys((first, last)):
            key = hou.Keyframe()
            key.setFrame(frame)
            key.setValue(frame)
            key.setExpression('linear()', hou.exprLanguage.Hscript)
            keys.append(key)
        node.parm('mmv2frame').setKeyframes(keys)
    return node


def reorder_curve(host, source, destination):
    import hou

    if source == destination:
        return
    fields = ('curveid', 'curvename', 'curvepattern', 'curvebypass', 'mmv2frame')
    def snapshot(index):
        result = []
        for field in fields:
            parm = host.parm(f'{field}{index}')
            keys = parm.keyframes()
            extrapolation = (tuple(parm.keyframeExtrapolation(side) for side in (True, False))
                             if keys and not isinstance(keys[0], hou.StringKeyframe) else None)
            value = None if keys else (parm.unexpandedString() if parm.parmTemplate().type() == hou.parmTemplateType.String
                                       else parm.eval())
            result.append((keys, value, extrapolation))
        return result

    indices = range(min(source, destination), max(source, destination) + 1)
    values = [snapshot(index) for index in indices]
    moving = values.pop(source - min(source, destination))
    values.insert(destination - min(source, destination), moving)
    with hou.undos.group('Reorder time curves'):
        for index, entry in zip(indices, values):
            for field, (keys, value, extrapolation) in zip(fields, entry):
                parm = host.parm(f'{field}{index}')
                parm.deleteAllKeyframes()
                if keys:
                    parm.setKeyframes(keys)
                    if extrapolation:
                        for side, mode in zip((True, False), extrapolation):
                            parm.setKeyframeExtrapolation(side, mode)
                else:
                    parm.set(value)


@dataclass(frozen=True)
class Clipboard:
    kind: str
    name: str
    bypassed: bool
    parms: tuple


def copy(node):
    import hou
    kind = kind_of(node)
    names = ('t', 'r', 's', 'shear', 'p', 'pr', 'scale', 'xOrd', 'rOrd', 'xforminworldspace',
             'setabsolutexform', 'usexformcommonapi') if kind == 'offset' else ('mmv2frame',)
    parms = []
    for name in names:
        for parm in node.parmTuple(name):
            keys = parm.keyframes()
            extrapolation = (tuple(parm.keyframeExtrapolation(side) for side in (True, False))
                             if keys and not isinstance(keys[0], hou.StringKeyframe) else ())
            parms.append((name if kind == 'curve' else parm.name(), keys, None if keys else parm.eval(), extrapolation))
    return Clipboard(kind, node.userData('mmv2_layer_name') or node.name(), node.isBypassed(), tuple(parms))


def paste(host, paths, clipboard):
    import hou
    with hou.undos.group(tr('paste_' + ('layer' if clipboard.kind == 'offset' else 'curve'))):
        node = add(host, paths) if clipboard.kind == 'offset' else add_curve(host, paths)
        names = {layer.name for layer in collect(host) if layer.node_id != node.sessionId()}
        name = clipboard.name
        suffix = 2
        while name in names:
            name = f'{clipboard.name} {suffix}'
            suffix += 1
        node.setUserData('mmv2_layer_name', name)
        for parm_name, keys, value, extrapolation in clipboard.parms:
            parm = node.parm(parm_name)
            parm.deleteAllKeyframes()
            if keys:
                parm.setKeyframes(keys)
                for side, mode in zip((True, False), extrapolation):
                    parm.setKeyframeExtrapolation(side, mode)
            else:
                parm.set(value)
        node.bypass(clipboard.bypassed)
        if clipboard.kind == 'offset':
            update_warning(host)
    return node


def remove(node):
    import hou
    host = node.parent() if isinstance(node, Curve) else _host(node)
    _require_converted(host)
    kind = kind_of(node)
    with hou.undos.group(tr('remove_' + ('curve' if kind == 'curve' else 'layer'))):
        if kind == 'curve':
            host.parm('curves').removeMultiParmInstance(node.index() - 1)
        else:
            source = node.input(0)
            for connection in node.outputConnections():
                connection.outputNode().setInput(connection.inputIndex(), source)
            node.destroy()
        if kind == 'offset':
            update_warning(host)


def toggle(node):
    import hou
    _require_converted(node.parent() if isinstance(node, Curve) else _host(node))
    with hou.undos.group(tr('toggle_' + ('curve' if kind_of(node) == 'curve' else 'layer'))):
        node.bypass(not node.isBypassed())
        if kind_of(node) == 'offset':
            update_warning(_host(node))


def rename(node, name):
    import hou
    _require_converted(node.parent() if isinstance(node, Curve) else _host(node))
    if not name.strip():
        raise ValueError(tr('layer_name_required'))
    with hou.undos.group(tr('rename_layer')):
        node.setUserData('mmv2_layer_name', name.strip())
        if kind_of(node) == 'offset':
            update_warning(_host(node))


def scope(node):
    import hou
    if hou.isUIAvailable():
        tuples = [node.parmTuple(name) for name in KINDS[kind_of(node)]['parms']]
        hou.playbar.setChannelList(hou.playbar.channelListFromParmTuples(tuples))
    host = node.parent() if isinstance(node, Curve) else _host(node)
    for layer in nodes(host) + curve_nodes(host):
        for name in KINDS[kind_of(layer)]['parms']:
            for parm in layer.parmTuple(name):
                parm.setScope(layer == node)


def select(node, viewer=None):
    import hou
    if isinstance(node, Curve):
        scope(node)
        return
    with hou.undos.disabler():
        node.setCurrent(True, clear_all_selected=True)
        if hou.isUIAvailable():
            viewer = viewer or hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
            if viewer is not None:
                viewer.setPwd(node.parent())
                viewer.setCurrentNode(node)
                source = node.input(0)
                stage = source.stage() if source is not None else None
                paths = (hou.LopSelectionRule(node.evalParm('primpattern')).expandedPaths(stage=stage)
                         if stage is not None else ())
                state = node.type().defaultState()
                if state:
                    viewer.setCurrentState(state)
                else:
                    viewer.enterCurrentNodeState()
                if paths:
                    viewer.setCurrentSceneGraphSelection(tuple(str(path) for path in paths))
        scope(node)
