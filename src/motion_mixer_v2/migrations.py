"""Versioned upgrades for saved Motion Mixer nodes."""

_copy_in_progress = False
_pending = set()


def _after_load(event, **kwargs):
    import hou
    if event not in (hou.hipFileEventType.AfterLoad, hou.hipFileEventType.AfterMerge):
        return
    hou.hipFile.removeEventCallback(_after_load)
    pending = tuple(_pending)
    _pending.clear()
    for identity in pending:
        node = hou.nodeBySessionId(identity)
        if node is not None:
            _migrate_now(node)


def _output_range(node):
    from .output_range import migrate
    migrate(node)


def _layer_sampling(node):
    from .rows import LAYER_TYPES
    if node.type().name() in LAYER_TYPES:
        from .layers import migrate_single_sampling
        migrate_single_sampling(node)


def _locked_layers(node):
    from .rows import LAYER_TYPES
    if node.type().name() in LAYER_TYPES and node.node('layers') is None:
        from .hda_migration import convert
        return convert(node)
    return True


def _speed_expressions(node):
    import re
    import hou
    from .rows import LAYER_TYPES, SPEED_EXPRESSION, parm_name
    if node.type().name() not in LAYER_TYPES:
        return
    for index in range(1, node.evalParm('rows') + 1):
        parm = node.parm(parm_name('speed', index))
        keys = parm.keyframes()
        if (len(keys) == 1 and keys[0].isExpressionSet() and
                re.fullmatch(r"__import__\('motion_mixer_v2\.lop', fromlist=\['speed'\]\)\.speed\(hou\.pwd\(\), \d+\)",
                             keys[0].expression())):
            parm.setExpression(SPEED_EXPRESSION, hou.exprLanguage.Python)


STEPS = (_output_range, _layer_sampling, None, None, _locked_layers, _speed_expressions)
VERSION = len(STEPS)


def mark_created(node):
    import hou
    with hou.undos.disabler():
        node.setUserData('mmv2_schema', str(VERSION))


def migrate(node):
    import hou
    if _copy_in_progress:
        return
    if hou.hipFile.isLoadingHipFile():
        _pending.add(node.sessionId())
        if _after_load not in hou.hipFile.eventCallbacks():
            hou.hipFile.addEventCallback(_after_load)
        return
    _migrate_now(node)


def _migrate_now(node):
    import hou
    version = int(node.userData('mmv2_schema') or 0)
    with hou.undos.disabler():
        from .rows import LAYER_TYPES
        if version < VERSION and node.type().name() in LAYER_TYPES and node.node('layers') is None:
            if not _locked_layers(node):
                return
            _speed_expressions(node)
            node.setUserData('mmv2_schema', str(VERSION))
            return
        for index in range(version, VERSION):
            step = STEPS[index]
            if step is not None and step(node) is False:
                return
            node.setUserData('mmv2_schema', str(index + 1))
