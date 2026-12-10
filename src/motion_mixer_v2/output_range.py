"""Resolve node output frames and migrate pre-mode assets."""

# Tagged defaults distinguish omitted old defaults from saved manual values on HIP load.
DEFAULT_EXPRESSIONS = ('int(1) # mmv2 default start', 'int(240) # mmv2 default end')
FALLBACK_RANGE = (1, 100)


def has_valid_stage_range(stage):
    return (stage is not None and stage.HasAuthoredTimeCodeRange()
            and stage.GetEndTimeCode() > stage.GetStartTimeCode())


def stage_frame_range(stage):
    import hou
    if has_valid_stage_range(stage):
        factor = hou.fps() / stage.GetTimeCodesPerSecond()
        return stage.GetStartTimeCode() * factor, stage.GetEndTimeCode() * factor
    return float(FALLBACK_RANGE[0]), float(FALLBACK_RANGE[1])


def effective_range(node, stage=None):
    if node.evalParm('outputrangemode') == 1:
        return node.evalParmTuple('outputrange')
    if stage is None:
        source = node.input(0)
        stage = source.stage() if source is not None else None
    return tuple(int(value) for value in stage_frame_range(stage))


def migrate(node):
    import hou
    if node.userData('mmv2_output_range_mode') is not None:
        return
    old = ("int(hou.contextOption('rfstart'))", "int(hou.contextOption('rfend'))")
    parms = node.parmTuple('outputrange')
    expressions = [parm.keyframes() for parm in parms]
    is_default = any(all(keys and all(key.expression() == expected for key in keys)
                         for keys, expected in zip(expressions, defaults))
                     for defaults in (old, DEFAULT_EXPRESSIONS))
    with hou.undos.disabler():
        if is_default:
            parms.deleteAllKeyframes()
            parms.set((1, 240))
        node.parm('outputrangemode').set(0 if is_default else 1)
        node.setUserData('mmv2_output_range_mode', '1')
