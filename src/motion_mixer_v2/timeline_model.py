from dataclasses import dataclass, replace
import math
import re

from .retime import Row, Segment, action_range, progress, animated_groups
from . import rows as row_codec
from .motion import read_motion
from .strings import tr


@dataclass(frozen=True)
class Section:
    name: str
    path: str
    collapsed: bool
    errors: tuple[str, ...]
    error_paths: tuple[str, ...]
    rows: tuple[Row, ...]
    node_id: int
    layers: tuple = ()
    output_mode: str = 'input'
    output_range: tuple[int, int] = (1, 240)
    row_spans: tuple[tuple[int, float], ...] = ()
    row_stagger_counts: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class RowGroup:
    path: str
    children: tuple['RowGroup | Row', ...]


def row_tree(section):
    roots, fallback = [], []
    groups = {}
    for row in section.rows:
        target = row.target.strip()
        if target not in row.paths:
            fallback.append(row)
            continue
        children = roots
        parts = target.split('/')[1:-1]
        for depth in range(1, len(parts) + 1):
            path = '/' + '/'.join(parts[:depth])
            if path not in groups:
                groups[path] = []
                children.append(path)
            children = groups[path]
        children.append(row)

    def freeze(values):
        return tuple(RowGroup(value, freeze(groups[value])) if isinstance(value, str) else value
                     for value in values)

    return freeze(roots) + tuple(fallback)


def dependency_nodes(root):
    import hou
    visited = set()
    ordered = []

    def visit(node):
        if (node is None or not (isinstance(node, hou.LopNetwork) or
                     node.type().category() == hou.lopNodeTypeCategory())
                or node.sessionId() in visited):
            return
        visited.add(node.sessionId())
        for source in node.inputs():
            visit(source)
        if (node.type().name() not in row_codec.LAYER_TYPES
                and node.childTypeCategory() == hou.lopNodeTypeCategory()
                and hasattr(node, 'displayNode')):
            display = node.displayNode()
            if display is not node:
                visit(display)
        ordered.append(node)

    visit(root)
    return tuple(ordered)


def retime_nodes(root):
    return tuple(node for node in dependency_nodes(root)
                 if node.type().name() in row_codec.LAYER_TYPES)


def _row(node, index):
    return row_codec.read_row(node, index)


def _paths(stage, target, snapshot=None, matches=None):
    import hou
    if matches is None:
        matches = set(str(path) for path in hou.LopSelectionRule(target).expandedPaths(stage=stage))
    if snapshot is None:
        snapshot = read_motion(stage, matches)
    animated = tuple(dict.fromkeys(animated_groups(snapshot, matches).values()))
    if animated:
        return animated
    paths = []
    for path in snapshot.scene_order:
        if path in matches and not any(path.startswith(parent + '/') for parent in paths):
            paths.append(path)
    return tuple(paths)


def _foreign_error_paths(messages):
    # Text extraction is only for errors originating in foreign LOP nodes.
    import hou
    return tuple(path for message in messages
                 for match in re.findall(r"/[^\s,\]\)'\"<>]+", message)
                 if hou.node(path := match.rstrip('.,:;')) is None)


def collect(root=None, *, upstream=True):
    import hou
    from . import layers
    if root is None:
        network = hou.node('/stage')
        root = network.displayNode() if network is not None else None
    nodes = retime_nodes(root) if upstream else (
        (root,) if root is not None and root.type().name() in row_codec.LAYER_TYPES else ())
    sections = []
    for node in nodes:
        rows = row_codec.read_rows(node)
        errors = []
        try:
            node.stage()
        except hou.Error as error:
            errors.append(str(error))
        if node.errors():
            errors = list(node.errors())
        row_warnings = node.cachedUserData('mmv2_row_warnings') or {}
        rows = tuple(replace(row, warning=row_warnings.get(row.index, '')) for row in rows)
        row_spans = []
        row_stagger_counts = []
        source = node.input(0)
        if source is None:
            if not errors:
                errors.append(tr('no_input'))
        else:
            try:
                stage = source.stage()
                if stage is None:
                    if not errors:
                        errors.extend(source.errors() or (tr('no_stage'),))
                    stage_rows = ()
                else:
                    stage_rows = rows
                matches_by_row = {}
                for row in stage_rows:
                    try:
                        matches_by_row[row.index] = set(str(path) for path in
                            hou.LopSelectionRule(row.target).expandedPaths(stage=stage))
                    except hou.Error as error:
                        if not errors:
                            errors.append(str(error))
                requested = set().union(*matches_by_row.values())
                snapshot = read_motion(stage, requested) if stage is not None else None
                resolved = [replace(row, paths=_paths(stage, row.target, snapshot, matches_by_row[row.index]))
                            if row.index in matches_by_row else row for row in stage_rows]
                if stage is not None and snapshot is not None:
                    fps = hou.fps()
                    tcps = snapshot.tcps or fps
                    for row in resolved:
                        matches = matches_by_row.get(row.index)
                        if not matches:
                            continue
                        a, b = action_range(snapshot, matches)
                        row_spans.append((row.index, max(0.0, (b - a) * fps / tcps)))
                        groups = animated_groups(snapshot, matches)
                        row_stagger_counts.append((row.index, len(dict.fromkeys(groups.values()))))
                    rows = tuple(resolved)
            except hou.Error as error:
                if not errors:
                    errors.append(str(error))
        messages = tuple(dict.fromkeys(errors))
        pending = [node] if messages else []
        seen = set()
        mm_errors, foreign_errors = [], []
        while pending and len(seen) < 64:
            item = pending.pop(0)
            if item is None or item.sessionId() in seen or item.type().category() != hou.lopNodeTypeCategory():
                continue
            seen.add(item.sessionId())
            item_errors = item.errors()
            name = item.type().name().split('::')[-1]
            if name.startswith('mmv2_') or name in ('mm_layer', 'mm_stage', 'mm_stage_merge'):
                error = item.cachedUserData('mmv2_row_error')
                # A failed upstream input can leave this node's previous error cached.
                if error and any(message in messages and message.endswith(error['message'] + ').')
                                 for message in item_errors):
                    mm_errors.append(error)
            else:
                foreign_errors.extend(error for error in item_errors
                                      if any(error in message for message in messages))
            pending.extend(item.inputs())
        paths = [path for error in mm_errors for path in error['paths']]
        foreign_errors = [error for error in foreign_errors
                          if not any(detail['message'] in error for detail in mm_errors)]
        if foreign_errors:
            paths.extend(_foreign_error_paths(foreign_errors))
        paths = tuple(dict.fromkeys(paths))
        out_mode = 'manual' if node.parm('outputrangemode') is not None and node.evalParm('outputrangemode') == 1 else 'input'
        out_range = tuple(int(v) for v in node.evalParmTuple('outputrange')) if node.parmTuple('outputrange') is not None else (1, 240)
        sections.append(Section(node.name(), node.path(), bool(node.evalParm('mmv2_collapsed')),
                                messages, paths, rows, node.sessionId(), layers.collect(node),
                                out_mode, out_range, tuple(row_spans), tuple(row_stagger_counts)))
    return tuple(sections)


def _timing(node, index, **changes):
    row = replace(_row(node, index), segments=(), **changes)
    row.validate()
    return changes


def move(node, row, start):
    import hou
    values = _timing(node, row, start=start)
    with hou.undos.group(tr('move')):
        row_codec.write_row(node, row, **values)


def set_duration(node, row, duration, start=None, easein=None, easeout=None):
    import hou
    changes = {'duration': duration}
    if start is not None:
        changes['start'] = start
    if easein is not None:
        changes['ease_in'] = easein
    if easeout is not None:
        changes['ease_out'] = easeout
    values = _timing(node, row, **changes)
    with hou.undos.group(tr('duration')):
        row_codec.write_row(node, row, **values)


def set_ease(node, row, easein, easeout):
    import hou
    values = _timing(node, row, ease_in=easein, ease_out=easeout)
    with hou.undos.group(tr('ease')):
        row_codec.write_row(node, row, **values)


def _segments(node, row):
    item = _row(node, row)
    return list(item.segments) if item.segments else [
        Segment(item.start, item.duration, 0, 1, item.ease_in, item.ease_out)]


def _write_segment(node, row, index, segment):
    row_codec.write_segment(node, row, index, **{field.attr: getattr(segment, field.attr)
                                                  for field in row_codec.SEGMENT_FIELDS})


def cut_segment(node, row, index, frame):
    import hou
    segments = _segments(node, row)
    segment = segments[index]
    left_duration = frame - segment.start
    right_duration = segment.duration - left_duration
    if left_duration <= 0 or right_duration <= 0:
        raise ValueError('Cut must be inside the segment')
    u = segment.u0 + (segment.u1 - segment.u0) * progress(frame, segment)
    left = Segment(segment.start, left_duration, segment.u0, u, min(segment.ease_in, left_duration), 0)
    right = Segment(frame, right_duration, u, segment.u1, 0, min(segment.ease_out, right_duration))
    with hou.undos.group(tr('duration')):
        count = node.parm(row_codec.parm_name('segments', row))
        if count.eval() == 0:
            count.insertMultiParmInstance(0)
        count.insertMultiParmInstance(index + 1)
        _write_segment(node, row, index, left)
        _write_segment(node, row, index + 1, right)


def move_segment(node, row, index, start):
    import hou
    if row_codec.read_field(node, row, 'segments') == 0:
        return move(node, row, start)
    segments = _segments(node, row)
    segment = segments[index]
    if index:
        start = max(start, segments[index - 1].start + segments[index - 1].duration)
    if index + 1 < len(segments):
        start = min(start, segments[index + 1].start - segment.duration)
    with hou.undos.group(tr('move')):
        row_codec.write_segment(node, row, index, start=start)


def stretch_segment(node, row, index, start, duration):
    import hou
    segments = _segments(node, row)
    segment = segments[index]
    end = start + duration
    if index:
        start = max(start, segments[index - 1].start + segments[index - 1].duration)
    if index + 1 < len(segments):
        end = min(end, segments[index + 1].start)
    duration = end - start
    if duration <= 0:
        raise ValueError('Segment duration must be positive')
    ratio = duration / segment.duration
    if row_codec.read_field(node, row, 'segments') == 0:
        return set_duration(node, row, duration, start, segment.ease_in * ratio, segment.ease_out * ratio)
    with hou.undos.group(tr('duration')):
        row_codec.write_segment(node, row, index, start=start, duration=duration,
                                ease_in=segment.ease_in * ratio, ease_out=segment.ease_out * ratio)


def merge_segment(node, row, index):
    import hou
    segments = _segments(node, row)
    left, right = segments[index:index + 2]
    merged = Segment(left.start, right.start + right.duration - left.start,
                     left.u0, right.u1, left.ease_in, right.ease_out)
    with hou.undos.group(tr('duration')):
        if len(segments) == 2 and merged.u0 == 0 and merged.u1 == 1:
            node.parm(row_codec.parm_name('segments', row)).set(0)
            values = {'start': merged.start, 'duration': merged.duration,
                      'ease_in': merged.ease_in, 'ease_out': merged.ease_out}
            current = _row(node, row)
            changed = {name: value for name, value in values.items() if getattr(current, name) != value}
            if changed:
                row_codec.write_row(node, row, **changed)
        else:
            node.parm(row_codec.parm_name('segments', row)).removeMultiParmInstance(index + 1)
            _write_segment(node, row, index, merged)


def selection_target(node, paths=None, selection_provider=None, *, exclude=()):
    import hou
    provider = selected_paths if selection_provider is None else selection_provider
    paths = tuple(provider(node) if paths is None else paths)
    if not paths:
        return ''
    source = node.input(0)
    if source is None:
        raise ValueError(tr('no_input'))
    stage = source.stage()
    if stage is None:
        raise ValueError('\n'.join(source.errors()) or tr('no_stage'))
    requested = set(paths)
    snapshot = read_motion(stage, requested, ancestors=False)
    ordered = tuple(path for path in snapshot.scene_order if path in requested)
    missing = requested.difference(ordered)
    if missing:
        raise ValueError(tr('missing_paths', paths=', '.join(sorted(missing))))
    excluded = set(exclude)
    seen, skipped = set(), set()
    for path in paths:
        if path in seen or path in excluded:
            skipped.add(path)
        seen.add(path)
    if skipped and hou.isUIAvailable():
        hou.ui.setStatusMessage(tr('selection_skipped', paths=', '.join(path for path in ordered if path in skipped)))
    return ' '.join(path for path in ordered if path not in excluded)


def watch_rows(node):
    if node.cachedUserData('mmv2_rows_change') is not None:
        return
    node.setCachedUserData('mmv2_rows_change', (node.evalParm('rows'), ()))
    node.addParmCallback(_rows_count_changed, ('rows',))


def _rows_count_changed(node, **kwargs):
    previous, _ = node.cachedUserData('mmv2_rows_change')
    count = node.evalParm('rows')
    if count != previous:
        pending = tuple(range(previous + 1, count + 1))
        node.setCachedUserData('mmv2_rows_change', (count, pending))


def default_duration(node, index):
    import hou
    from pxr import Sdf
    from .output_range import FALLBACK_RANGE, has_valid_stage_range
    source = node.input(0)
    stage = source.stage() if source is not None else None
    if stage is not None:
        target = row_codec.read_field(node, index, 'target')
        paths = (tuple(str(p) for p in hou.LopSelectionRule(target).expandedPaths(stage=stage)
                       if p != Sdf.Path.absoluteRootPath) if target.strip() else ())
        if paths:
            snapshot = read_motion(stage, paths, ancestors=False)
            times = [time for path in paths if path in snapshot.prims
                     for attr in snapshot.prims[path].attributes.values() for time in attr.times]
            if times and max(times) > min(times):
                return (max(times) - min(times)) * hou.fps() / stage.GetTimeCodesPerSecond()
        if has_valid_stage_range(stage):
            span = stage.GetEndTimeCode() - stage.GetStartTimeCode()
            if span > 0:
                return span * hou.fps() / stage.GetTimeCodesPerSecond()
    if (hasattr(node, 'parm') and node.parm('outputrangemode') is not None
            and node.evalParm('outputrangemode') == 1):
        first, last = node.evalParmTuple('outputrange')
        if last > first:
            return float(last - first)
    return float(FALLBACK_RANGE[1] - FALLBACK_RANGE[0])


def _mark_auto_duration(node, index, duration):
    tracked = dict(node.cachedUserData('mmv2_auto_durations') or {})
    tracked[index] = float(duration)
    node.setCachedUserData('mmv2_auto_durations', tracked)


def target_changed(kwargs):
    """Recompute default duration when a manually added empty row gets its first target."""
    node = kwargs.get('node')
    parm = kwargs.get('parm')
    if node is None or parm is None:
        return
    indices = parm.multiParmInstanceIndices()
    if not indices:
        return
    index = indices[0]
    if not row_codec.read_field(node, index, 'target').strip():
        return
    if row_codec.read_field(node, index, 'segments') > 0:
        return
    tracked = node.cachedUserData('mmv2_auto_durations') or {}
    current = float(row_codec.read_field(node, index, 'duration'))
    if current > 0 and index not in tracked:
        return
    if index in tracked and abs(current - tracked[index]) > 1e-6:
        return
    dur = default_duration(node, index)
    if abs(dur - current) > 1e-6:
        row_codec.write_row(node, index, duration=dur)
    tracked = dict(tracked)
    tracked.pop(index, None)
    node.setCachedUserData('mmv2_auto_durations', tracked)


def initialize_row(node, index, target):
    row_codec.write_row(node, index, target=target)
    row_codec.write_row(node, index, duration=default_duration(node, index))


def rows_changed(kwargs, selection_provider=None):
    import hou
    node = kwargs['node']
    _rows_count_changed(node)
    count, pending = node.cachedUserData('mmv2_rows_change')
    node.setCachedUserData('mmv2_rows_change', (count, ()))
    if not pending:
        return
    # Batch: one row per selected prim. Empty new rows take the selected paths in order;
    # rows are appended for any paths left over. An empty selection leaves rows empty.
    selected = tuple((selected_paths if selection_provider is None else selection_provider)(node))
    existing = {row_codec.read_field(node, index, 'target').strip() for index in range(1, count + 1)}
    paths = selection_target(node, selected, exclude=existing).split()
    empty = [index for index in pending if not row_codec.read_field(node, index, 'target').strip()]
    with hou.undos.group(tr('new_row')):
        for index, path in zip(empty, paths):
            initialize_row(node, index, path)
        for index in pending:
            if index not in empty[:len(paths)]:
                dur = default_duration(node, index)
                row_codec.write_row(node, index, duration=dur)
                if not row_codec.read_field(node, index, 'target').strip():
                    _mark_auto_duration(node, index, dur)
        extra = paths[len(empty):]
        if extra and empty:
            start = empty[-1]
            for offset, path in enumerate(extra):
                node.parm('rows').insertMultiParmInstance(start + offset)
                initialize_row(node, start + offset + 1, path)
        if selected:
            for index in reversed(empty[len(paths):]):
                node.parm('rows').removeMultiParmInstance(index - 1)
    node.setCachedUserData('mmv2_rows_change', (node.evalParm('rows'), ()))


def add_row(node, paths=None):
    import hou
    paths = tuple(selected_paths(node) if paths is None else paths)
    if not paths:
        raise ValueError(tr('no_selection'))
    count = node.evalParm('rows')
    existing = {row_codec.read_field(node, index, 'target').strip() for index in range(1, count + 1)}
    paths = selection_target(node, paths, exclude=existing).split()
    if not paths:
        return None
    with hou.undos.group(tr('new_row')):
        for offset, path in enumerate(paths):
            node.parm('rows').insertMultiParmInstance(count + offset)
            initialize_row(node, count + offset + 1, path)
    if node.cachedUserData('mmv2_rows_change') is not None:
        node.setCachedUserData('mmv2_rows_change', (node.evalParm('rows'), ()))
    return count + 1


def delete_row(node, row):
    import hou
    _row(node, row)
    with hou.undos.group(tr('delete_row')):
        node.parm('rows').removeMultiParmInstance(row - 1)


def toggle_reverse(node, row):
    import hou
    value = not _row(node, row).reverse
    with hou.undos.group(tr('reverse')):
        row_codec.write_row(node, row, reverse=value)


def reset_ease(node, row):
    import hou
    values = _timing(node, row, ease_in=0.0, ease_out=0.0)
    with hou.undos.group(tr('reset_ease')):
        row_codec.write_row(node, row, **values)


def set_collapsed(node, collapsed):
    import hou
    with hou.undos.group(tr('collapse' if collapsed else 'expand')):
        node.parm('mmv2_collapsed').set(bool(collapsed))


def set_row_fields(node, row, **fields):
    import hou
    current = _row(node, row)
    merged = replace(current, **{k: v for k, v in fields.items() if k in ('start', 'duration', 'ease_in', 'ease_out', 'reverse', 'pre_hold', 'post_hold', 'stagger')})
    merged.validate()
    with hou.undos.group(tr('edit_row_props')):
        row_codec.write_row(node, row, **fields)


def set_output_range(node, mode, first=None, last=None):
    import hou
    with hou.undos.group(tr('output_range_label')):
        node.parm('outputrangemode').set(1 if mode == 'manual' else 0)
        if first is not None and last is not None:
            if first > last:
                raise ValueError(tr('output_range'))
            node.parmTuple('outputrange').set((int(first), int(last)))


def sequence_stagger(rows, selected, gap):
    """Chain selected bars end-to-start with a fixed frame gap."""
    ordered = list(selected)
    if len(ordered) < 2:
        return {key: rows[key[0]][key[1]] for key in ordered}
    amounts = {ordered[0]: 0.0}
    prev_start, prev_dur, _, _ = rows[ordered[0][0]][ordered[0][1]]
    cursor = prev_start + prev_dur
    for key in ordered[1:]:
        cur_start, cur_dur, _, _ = rows[key[0]][key[1]]
        target_start = cursor + gap
        amounts[key] = target_start - cur_start
        cursor = target_start + cur_dur
    return batch_timing(rows, ordered, 'body', amounts)


def selection_network(node):
    import hou
    while node is not None and not isinstance(node, hou.LopNetwork):
        node = node.parent()
    return node


def selected_paths(lop_node):
    network = selection_network(lop_node)
    return tuple(network.selection()) if network is not None else ()


def row_paths(node, row):
    value = _row(node, row)
    source = node.input(0)
    if source is None:
        return ()
    stage = source.stage()
    return _paths(stage, value.target) if stage is not None else ()


def select_row(node, row, paths=None):
    import hou
    network = selection_network(node)
    if network is not None:
        with hou.undos.disabler():
            network.setSelection(row_paths(node, row) if paths is None else paths)


def highlighted_rows(section, paths):
    highlighted = set()
    for selected in paths:
        exact = [row.index for row in section.rows if selected in row.paths]
        if exact:
            highlighted.update(exact)
            continue
        ancestors = [(len(path), row.index) for row in section.rows for path in row.paths
                     if selected.startswith(path + '/')]
        if ancestors:
            highlighted.add(max(ancestors, key=lambda item: item[0])[1])
    return tuple(row.index for row in section.rows if row.index in highlighted)


def row_layers(section):
    owners = {
        row.target.strip(): row.index for row in section.rows
        if row.target.strip() and (row.target.strip() in row.paths
                                   or tuple(row.target.split()) != row.paths)
    }
    grouped = {None: []}
    for layer in section.layers:
        raw = ' '.join(layer.paths).strip()
        owner = owners.get(raw) if raw in owners else (owners.get(layer.paths[0]) if len(layer.paths) == 1 else None)
        grouped.setdefault(owner, []).append(layer)
    return {index: tuple(values) for index, values in grouped.items()}


def layer_intervals(section, layer):
    owners = {row.target.strip(): row for row in section.rows if row.target.strip()}
    raw = ' '.join(layer.paths).strip()
    if raw in owners:
        row = owners[raw]
        return tuple((segment.start, segment.start + segment.duration) for segment in (row.segments or (row,)))
    return tuple((segment.start, segment.start + segment.duration)
                 for path in layer.paths if path in owners
                 for row in (owners[path],) for segment in (row.segments or (row,)))


def batch_timing(rows, selected, part, delta, pivot=None):
    """Return selected timing values after one shared, neighbor-limited gesture.

    rows maps row identities to ordered (start, duration, ease-in, ease-out) tuples;
    selected contains (row identity, segment index) pairs.
    """
    originals = {(key, index): values for key, segments in rows.items()
                 for index, values in enumerate(segments)}
    chosen = {key: originals[key] for key in selected}
    if len(chosen) == 1 and pivot is None:
        key, original = next(iter(chosen.items()))
        amount = delta[key] if isinstance(delta, dict) else delta
        if amount == 0:
            return {key: original}
        row, index = key
        start, duration, easein, easeout = original
        lower = (rows[row][index - 1][0] + rows[row][index - 1][1]
                 if index else -math.inf)
        upper = rows[row][index + 1][0] if index + 1 < len(rows[row]) else math.inf
        if part == 'body':
            start += amount
        elif part == 'left':
            duration = max(1, original[1] - amount)
            start += original[1] - duration
        elif part == 'right':
            duration = max(1, original[1] + amount)
        elif part == 'easein':
            easein = min(max(0.0, easein + amount), duration - easeout)
        elif part == 'easeout':
            easeout = min(max(0.0, easeout - amount), duration - easein)
        start, duration = round(start), max(1, round(duration))
        if part == 'body':
            if upper - lower < duration:
                start = min(max(start, lower), upper - original[1])
                return {key: (start, *original[1:])}
            start = min(max(start, lower), upper - duration)
        elif part == 'left':
            start = min(max(start, lower), original[0] + original[1] - 1)
            duration = original[0] + original[1] - start
        elif part == 'right':
            start = max(start, lower)
            if upper - start < 1:
                return {key: original}
            duration = min(duration, upper - start)
        if part in ('left', 'right'):
            ratio = duration / original[1] if original[1] > 0 else 0
            easein, easeout = original[2] * ratio, original[3] * ratio
        easein = min(round(easein), duration)
        easeout = min(round(easeout), duration - easein)
        return {key: (start, duration, easein, easeout)}
    if pivot is None:
        def transform(key, values):
            amount = round(delta[key] if isinstance(delta, dict) else delta)
            start, duration, easein, easeout = values
            if part == 'body':
                return start + amount, duration, easein, easeout
            change = -amount if part == 'left' else amount
            new_duration = duration + change
            return (start + amount if part == 'left' else start, new_duration,
                    easein * new_duration / duration, easeout * new_duration / duration)
    else:
        span = max(start + duration for start, duration, _, _ in chosen.values()) - min(
            start for start, _, _, _ in chosen.values())
        direction = 1 if pivot == min(v[0] for v in chosen.values()) else -1
        ratio = 1 + direction * delta / span
        def transform(key, values):
            start, duration, easein, easeout = values
            return pivot + (start - pivot) * ratio, duration * ratio, easein * ratio, easeout * ratio

    desired = {key: transform(key, values) for key, values in chosen.items()}
    limit = 1.0
    def constrain(initial, final, minimum=0):
        nonlocal limit
        if final < minimum:
            limit = min(limit, (initial - minimum) / (initial - final))
    for key, initial in chosen.items():
        constrain(initial[1], desired[key][1], min(1, initial[1]))
    for row, segments in rows.items():
        for index in range(len(segments) - 1):
            left, right = (row, index), (row, index + 1)
            a, b = originals[left], originals[right]
            aa, bb = desired.get(left, a), desired.get(right, b)
            constrain(b[0] - a[0] - a[1], bb[0] - aa[0] - aa[1])
    result = {key: [a + (b - a) * limit for a, b in zip(originals[key], values)]
              for key, values in desired.items()}
    if pivot is not None:
        for key, values in result.items():
            start = round(values[0])
            end = round(values[0] + values[1])
            values[0], values[1] = start, max(1, end - start)
        for row, segments in rows.items():
            for index in range(len(segments) - 1):
                left, right = (row, index), (row, index + 1)
                if left in result and right not in result:
                    result[left][1] = min(result[left][1], math.floor(originals[right][0]) - result[left][0])
                elif right in result and left not in result:
                    values = result[right]
                    end = values[0] + values[1]
                    values[0] = max(values[0], math.ceil(originals[left][0] + originals[left][1]))
                    values[1] = end - values[0]
        if any(values[1] < 1 for values in result.values()) or any(
                result.get((row, i), originals[row, i])[0] + result.get((row, i), originals[row, i])[1]
                > result.get((row, i + 1), originals[row, i + 1])[0]
                for row, segments in rows.items() for i in range(len(segments) - 1)):
            return {key: tuple(values) for key, values in chosen.items()}
        for key, values in result.items():
            original = originals[key]
            ratio = values[1] / original[1]
            values[2] = round(original[2] * ratio)
            values[3] = round(original[3] * ratio)
    for row, segments in rows.items():
        for index in range(len(segments) - 1):
            left, right = (row, index), (row, index + 1)
            a, b = result.get(left, originals[left]), result.get(right, originals[right])
            if a[0] + a[1] > b[0]:
                if left in result:
                    a[1] = math.nextafter(b[0] - a[0], -math.inf)
                elif right in result:
                    b[0] = a[0] + a[1]
    for values in result.values():
        values[2] = min(values[2], values[1])
        values[3] = min(values[3], max(0, values[1] - values[2]))
    return {key: tuple(values) for key, values in result.items()}
