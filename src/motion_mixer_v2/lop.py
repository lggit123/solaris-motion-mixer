from dataclasses import replace

from .output_range import effective_range
from .retime import PatchKey, RetimeCache, action_range, retime_layer
from . import rows as row_codec
from .motion import detach, read_motion
from .strings import tr
from .errors import CookError
from .cook_guard import guarded_cook


def localize_merge(node):
    from pathlib import Path
    import hou
    from .strings import language
    root = Path(__file__).resolve().parents[2] / 'houdini'
    library = root / ('localized/zh' if language() == 'zh' else 'otls') / 'motion_mixer_v2.hda'
    if node.type().definition().libraryFilePath() != str(library):
        hou.hda.installFile(str(library), change_oplibraries_file=False, force_use_assets=True)


# Keep golden error tracebacks stable when changing the load handler.

def rows_from_node(node, stage, indices=None):
    import hou
    from pxr import Sdf
    rows = []
    if indices is None:
        indices = range(1, node.evalParm('rows') + 1)
    for i in indices:
        target = row_codec.read_field(node, i, 'target')
        if not target.strip():
            continue
        rule = hou.LopSelectionRule(target)
        paths = tuple(str(p) for p in rule.expandedPaths(stage=stage)
                      if p != Sdf.Path.absoluteRootPath)
        if not paths:
            paths = tuple(part for part in target.split() if Sdf.Path.IsValidPathString(part)[0]
                          and Sdf.Path(part).IsAbsolutePath() and Sdf.Path(part).IsPrimPath())
            raise CookError('unresolved', paths=paths, row_index=i, index=i, target=target)
        try:
            row = row_codec.read_row(node, i)
            row = replace(row, paths=paths, explicit_paths=frozenset(paths).intersection(target.split()),
                          _validate=True)
        except CookError as error:
            error.row_index = i
            raise
        rows.append(row)
    return rows


def speed(node, index):
    source = node.input(0)
    if source is None:
        return 0.0
    stage = source.stage()
    rows = rows_from_node(node, stage, (index,))
    if not rows:
        return 0.0
    row = rows[0]
    a, b = action_range(stage, row.paths)
    import hou
    return (b - a) * hou.fps() / stage.GetTimeCodesPerSecond() / row.duration


@guarded_cook
def cook_retime(python_node):
    import hou
    import math
    from . import layers
    node = python_node.parent()
    source = node.input(0)
    node.setCachedUserData('mmv2_row_warnings', {})
    node.setCachedUserData('mmv2_row_error', None)
    if source is None:
        node.setCachedUserData('mmv2_row_error', CookError('no_input').details())
        raise hou.NodeError(tr('no_input'))
    stage = source.stage()
    first, last = effective_range(node, stage)
    try:
        rows = rows_from_node(node, stage)
        curves = {}
        claimed_paths = set()
        for curve in layers.curve_nodes(node):
            if curve.isBypassed():
                continue
            pattern = curve.evalParm('primpattern')
            parm = curve.parm('mmv2frame')
            mapped = tuple(parm.evalAtFrame(f) for f in range(first, last + 1))
            if not all(math.isfinite(value) for value in mapped):
                raise CookError('curve_finite', name=curve.userData('mmv2_layer_name') or curve.name())
            identity = all(abs(value - frame) <= 1e-9
                           for frame, value in zip(range(first, last + 1), mapped))
            for path in hou.LopSelectionRule(pattern).expandedPaths(stage=stage):
                path = str(path)
                if path in claimed_paths:
                    raise CookError('curve_overlap', paths=(path,), path=path)
                claimed_paths.add(path)
                if not identity:
                    curves[path] = mapped
        row_indices = [i for i in range(1, node.evalParm('rows') + 1)
                       if row_codec.read_field(node, i, 'target').strip()]
        paths = set(curves)
        paths.update(path for row in rows for path in row.paths)
        snapshot = read_motion(stage, paths)
        order = {path: i for i, path in enumerate(snapshot.scene_order)}
        rows = [replace(row, paths=tuple(sorted(row.paths, key=order.__getitem__))) for row in rows]
        signature = (source.sessionId(), snapshot.settings) if snapshot.cacheable else None
        input_keys = {path: snapshot.digest((path,)) for path in snapshot.prims} if signature else None
        indexed = list(zip(row_indices, rows))
        warnings = _single_sample_warnings(source, stage, snapshot, indexed, curves,
                                           first, last)
        for index, message in _row_conflict_warnings(indexed).items():
            warnings[index] = f'{warnings[index]}\n{message}' if index in warnings else message
        node.setCachedUserData('mmv2_row_warnings', warnings)
        stored = node.cachedUserData('mmv2_retime_cache')
        if signature is None or stored is None or stored.node_id != node.sessionId() or stored.signature != signature:
            stored = RetimeCache(node.sessionId(), signature)
        patch_key = PatchKey(tuple(rows), first, last, hou.fps(), tuple(sorted(curves.items())),
                             tuple(sorted(input_keys.items())) if input_keys is not None else None,
                             tuple(path for path in snapshot.scene_order if path in curves))
        if signature is not None and stored.patch_key == patch_key:
            patch = stored.patch
        else:
            stats = {}
            patch = retime_layer(snapshot, rows, first, last, hou.fps(), curves,
                                 cache=stored.entries if signature is not None else None,
                                 input_keys=input_keys, cache_stats=stats)
            if signature is not None:
                stored.patch_key = patch_key if stats.get('patch_cached', True) else None
                stored.patch = patch if stored.patch_key is not None else None
                stored.stats = stats
                node.setCachedUserData('mmv2_retime_cache', stored)
            else:
                node.destroyCachedUserData('mmv2_retime_cache', must_exist=False)
        node.setCachedUserData('mmv2_retime_cache_stats', stored.stats)
        if stored.stats.get('evicted', 0) or stored.stats.get('skipped', 0):
            import logging
            message = ('Retime cache budget: %d evicted, %d not stored' %
                       (stored.stats['evicted'], stored.stats['skipped']))
            python_node.addMessage(message)
            logging.getLogger(__name__).debug(message)
    except ValueError as error:
        if isinstance(error, CookError):
            node.setCachedUserData('mmv2_row_error', error.details())
        raise hou.NodeError(str(error)) from error
    del stage
    target = python_node.editableLayer()
    from pxr import Sdf
    with Sdf.ChangeBlock():
        for path in patch.rootPrims:
            _copy_properties(patch, target, path)
    for message in warnings.values():
        python_node.addWarning(message)


def _row_conflict_warnings(indexed_rows):
    from pxr import Sdf
    warnings = {}
    seen_paths = {}
    for index, row in indexed_rows:
        msgs = []
        matched = set(row.paths)
        missing_explicit = [
            part for part in row.target.split()
            if Sdf.Path.IsValidPathString(part)[0]
            and Sdf.Path(part).IsAbsolutePath()
            and Sdf.Path(part).IsPrimPath()
            and part not in matched
        ]
        if missing_explicit:
            msgs.append(tr('row_partial_missing', index=index, missing=', '.join(missing_explicit)))
        overlap_with = None
        overlap_path = None
        for path in row.paths:
            if path in seen_paths and overlap_with is None:
                overlap_with = seen_paths[path]
                overlap_path = path
            seen_paths.setdefault(path, index)
        if overlap_with is not None:
            msgs.append(tr('row_overlap', index=index, target=overlap_path.rsplit('/', 1)[-1], other=overlap_with))
        if msgs:
            warnings[index] = '\n'.join(msgs)
    return warnings


def _single_sample_warnings(source, stage, snapshot, indexed_rows, curves, first, last):
    import hou
    from pxr import Sdf

    rate = snapshot.tcps / hou.fps()
    if stage.HasAuthoredTimeCodeRange() and stage.GetEndTimeCode() > stage.GetStartTimeCode():
        identity_start = stage.GetStartTimeCode() / rate
        identity_duration = (stage.GetEndTimeCode() - stage.GetStartTimeCode()) / rate
    else:
        identity_start, identity_duration = first, last - first
    warnings = {}
    for index, row in indexed_rows:
        nonidentity = (row.segments or row.reverse or row.stagger or row.ease_in or row.ease_out
                       or abs(row.start - identity_start) > 1e-9
                       or abs(row.duration - identity_duration) > 1e-9
                       or any(path in curves for path in row.paths))
        if not nonidentity:
            continue
        for path in row.paths:
            ancestors, samples = [], []
            current_path = Sdf.Path(path)
            while current_path and current_path != Sdf.Path.absoluteRootPath:
                prim = snapshot.prims.get(str(current_path))
                if prim is None:
                    break
                ancestors.append(prim.path)
                samples.extend(attr.times for attr in prim.attributes.values())
                if prim.reset:
                    break
                current_path = current_path.GetParentPath()
            authored = [times for times in samples if times]
            frame = hou.frame()
            current = frame * rate
            if not any(len(times) == 1 and (abs(times[0] - current) <= 1e-6 or abs(times[0] - frame) <= 1e-6)
                       for times in authored):
                continue
            culprit = _single_sample_source(source, ancestors)
            key = 'single_sample_source' if culprit else 'single_sample'
            warnings[index] = tr(key, index=index, target=path.rsplit('/', 1)[-1], source=culprit)
            break
    return warnings


def _merge_single_sample_warnings(sources, snapshots):
    import hou
    messages = []
    seen = set()
    for index, (source, snapshot) in enumerate(zip(sources, snapshots)):
        rate = snapshot.tcps / hou.fps()
        frame = hou.frame()
        current = frame * rate
        for path in snapshot.scene_order:
            prim = snapshot.prims.get(path)
            if prim is None:
                continue
            authored = [attr.times for attr in prim.attributes.values() if attr.times]
            if not any(len(times) == 1 and (abs(times[0] - current) <= 1e-6 or abs(times[0] - frame) <= 1e-6)
                       for times in authored):
                continue
            culprit = _single_sample_source(source, (path,))
            if culprit is None:
                continue
            key = (index, culprit)
            if key in seen:
                continue
            seen.add(key)
            messages.append(tr('merge_single_sample_source', input=index + 1, target=path.rsplit('/', 1)[-1], source=culprit))
            break
    return messages


def _single_sample_source(source, paths):
    import hou
    pending = [source]
    seen = set()
    while pending and len(seen) < 64:
        node = pending.pop(0)
        if node is None or node.sessionId() in seen or node.type().category() != hou.lopNodeTypeCategory():
            continue
        seen.add(node.sessionId())
        name = node.type().name().split('::')[-1]
        if name.startswith('mmv2_') or name in ('mm_layer', 'mm_stage', 'mm_stage_merge'):
            continue
        sample = node.parm('sample_behavior')
        pattern = node.parm('primpattern')
        authored = node.parm('authortimesamples')
        single = (name == 'timeshift' or (sample and sample.evalAsString() == 'single')
                  or (name in ('sopimport', 'sopmodify') and authored
                      and authored.evalAsString() != 'never'))
        if not node.isBypassed() and single:
            if pattern and any(hou.text.patternMatch(pattern.evalAsString(), path) for path in paths):
                return node.path()
            if name == 'sopimport':
                output = node.evalParm('primpath').rstrip('/')
                if output and any(path == output or path.startswith(output + '/') for path in paths):
                    return node.path()
        pending.extend(node.inputs())
    return None


def _copy_properties(patch, target, prim):
    from pxr import Sdf
    dest = Sdf.CreatePrimInLayer(target, prim.path)
    for prop in prim.properties.values():
        if prop.name in dest.properties:
            dest.RemoveProperty(dest.properties[prop.name])
        Sdf.CopySpec(patch, prop.path, target, prop.path)
    for child in prim.nameChildren.values():
        _copy_properties(patch, target, child)


@guarded_cook
def cook_merge(python_node):
    import hou
    from .final_pose import read_xforms, merge_layer
    from pxr import Sdf
    node = python_node.parent()
    node.setCachedUserData('mmv2_row_error', None)
    sources = node.inputs()
    if len(sources) < 2 or any(source is None for source in sources):
        node.setCachedUserData('mmv2_row_error', CookError('merge_inputs').details())
        raise hou.NodeError(tr('merge_inputs'))
    first, last = effective_range(node, sources[0].stage())
    try:
        snapshots = []
        inputs = []
        signatures = []
        cacheable = True
        for index, source in enumerate(sources):
            snapshot = read_motion(source.stage(), (), all_xformables=True)
            signatures.append((source.sessionId(), snapshot.digest(snapshot.scene_order)))
            cacheable = cacheable and snapshot.cacheable
            inputs.append(None if snapshot.cacheable else
                          read_xforms(snapshot, first, last, hou.fps(), base=index == 0))
            snapshots.append(snapshot)
        key = (node.sessionId(), first, last, hou.fps(), tuple(signatures))
        stored = node.cachedUserData('mmv2_merge_cache')
        if cacheable and stored is not None and stored[0] == key:
            patch = stored[1]
        else:
            for index, snapshot in enumerate(snapshots):
                if inputs[index] is None:
                    safe_snapshot = snapshot if index == len(snapshots) - 1 else detach(snapshot)
                    inputs[index] = read_xforms(safe_snapshot, first, last, hou.fps(), base=index == 0)
            patch = merge_layer(inputs, first, last, hou.fps())
            if cacheable:
                node.setCachedUserData('mmv2_merge_cache', (key, patch))
            else:
                node.destroyCachedUserData('mmv2_merge_cache', must_exist=False)
        merge_warnings = _merge_single_sample_warnings(sources, snapshots)
        del snapshots, inputs
    except ValueError as error:
        if isinstance(error, CookError):
            node.setCachedUserData('mmv2_row_error', error.details())
        raise hou.NodeError(str(error)) from error
    target = python_node.editableLayer()
    with Sdf.ChangeBlock():
        for prim in patch.rootPrims:
            _copy_properties(patch, target, prim)
    for message in merge_warnings:
        python_node.addWarning(message)
