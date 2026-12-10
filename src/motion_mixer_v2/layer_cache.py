"""Reuse native Transform LOP output while its motion dependencies are unchanged."""
import re

from . import layers
from .motion import inactive_xform_digest, read_motion
from .output_range import effective_range
from .cook_guard import guarded_cook


def _apply_patch(patch, target, prim):
    from pxr import Sdf

    dest = Sdf.CreatePrimInLayer(target, prim.path)
    for name in prim.ListInfoKeys():
        if name == 'specifier':
            continue
        value = prim.GetInfo(name)
        if name == 'customData':
            value = dict(dest.customData, **value)
        dest.SetInfo(name, value)
    for prop in prim.properties.values():
        existing = target.GetPropertyAtPath(prop.path)
        fields = set(prop.ListInfoKeys())
        preserved = {}
        if existing:
            for name in existing.ListInfoKeys():
                if name not in fields and not (name == 'timeSamples' and 'default' in fields):
                    preserved[name] = existing.GetInfo(name)
        Sdf.CopySpec(patch, prop.path, target, prop.path)
        result = target.GetPropertyAtPath(prop.path)
        for name, value in preserved.items():
            result.SetInfo(name, value)
    for child in prim.nameChildren.values():
        _apply_patch(patch, target, child)


_INTERPOLATION = re.compile(r'(?:linear|bezier|cubic|constant|qlinear|qslerp)\(\)\Z')


@guarded_cook
def cook(node):
    import hou
    from pxr import Sdf

    host = node.parent()
    layer_nodes = layers.nodes(host)
    source = node.input(0)
    values = []
    safe = True
    for layer in layer_nodes:
        bypass = layer.isBypassed()
        if not bypass and layer.evalParm('sample_behavior') != 'multi':
            safe = False
        pattern = layer.evalParm('primpattern')
        parms = []
        for parm in layer.parms():
            if parm.parmTemplate().type() == hou.parmTemplateType.FolderSet:
                continue
            value = parm.evalAtFrame(1)
            keys = parm.keyframes()
            if parm.overrideTrack() is not None:
                safe = False
            if keys:
                for key in keys:
                    if key.isExpressionSet():
                        expression = key.expression()
                        sampling = (parm.name() in ('sample_f1', 'sample_f2') and
                                    expression == "__import__('motion_mixer_v2.output_range', fromlist=['effective_range']).effective_range(hou.pwd().parent().parent())[%d]" % (int(parm.name()[-1]) - 1))
                        if not sampling and (key.expressionLanguage() != hou.exprLanguage.Hscript or not _INTERPOLATION.fullmatch(expression)):
                            safe = False
                data = (tuple(key.asCode() for key in keys),
                        tuple(str(parm.keyframeExtrapolation(side)) for side in (True, False))
                        if not isinstance(keys[0], hou.StringKeyframe) else ())
            else:
                data = (value,)
                if isinstance(value, str):
                    raw = parm.unexpandedString()
                    if '$' in raw or '`' in raw:
                        safe = False
            parms.append((parm.name(), data))
        values.append((layer.sessionId(), bypass, pattern, tuple(parms)))
    stage = source.stage()
    if stage is None:
        raise hou.NodeError('\n'.join(source.errors()) or 'Layer cache input has no stage')
    targets = [tuple(str(path) for path in hou.LopSelectionRule(pattern).expandedPaths(stage=stage))
               if not bypass else () for _, bypass, pattern, _ in values]
    paths = {path for paths in targets for path in paths}
    if '/' in paths:
        paths.remove('/')
        safe = False
    stored = host.cachedUserData('mmv2_retime_cache')
    patch_key = stored.patch_key if stored else None
    input_keys = dict(patch_key.input_keys) if patch_key and patch_key.input_keys is not None else {}
    all_paths = set(paths)
    for path in tuple(paths):
        parent = Sdf.Path(path).GetParentPath()
        while parent != Sdf.Path.absoluteRootPath:
            all_paths.add(str(parent))
            parent = parent.GetParentPath()
    missing = all_paths - input_keys.keys()
    if missing:
        snapshot = read_motion(stage, missing, ancestors=False)
        extra = (snapshot.settings, snapshot.digest(missing))
        safe = safe and snapshot.cacheable
        del snapshot
    else:
        extra = None
    inactive, inactive_safe = inactive_xform_digest(stage, all_paths)
    safe = safe and inactive_safe and stored is not None and stored.patch is not None
    key = (tuple(sorted((path, input_keys[path]) for path in all_paths if path in input_keys)),
           extra, inactive, stored.signature if stored else None, stored.patch if stored else None,
           effective_range(host, stage), hou.fps(), stage.GetTimeCodesPerSecond(),
           tuple(targets), tuple(values))
    del stage
    cached = node.cachedUserData('mmv2_layer_cache')
    if not safe or cached is None or cached[0] != key:
        patch = Sdf.Layer.CreateAnonymous('mmv2-layers.usda')
        active = next((layer for layer in reversed(layer_nodes) if not layer.isBypassed()), None)
        if active is not None:
            result = active.stage()
            if result is None:
                raise hou.NodeError('\n'.join(active.errors()) or 'Layer cook failed')
            del result
            layer = active.activeLayer()
            if layer is not None and layer.rootPrims:
                patch.TransferContent(layer)
        if safe:
            node.setCachedUserData('mmv2_layer_cache', (key, patch))
        else:
            node.destroyCachedUserData('mmv2_layer_cache', must_exist=False)
    else:
        patch = cached[1]
    target = node.editableLayer()
    with Sdf.ChangeBlock():
        for prim in patch.rootPrims:
            _apply_patch(patch, target, prim)
