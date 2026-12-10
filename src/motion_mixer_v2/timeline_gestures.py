"""Qt-free timeline hit testing and gesture transitions.

Commands describe effects for the panel to perform after installing the returned state.
"""
from dataclasses import dataclass, replace
import math

from .timeline_model import batch_timing


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float

    def contains(self, point):
        x, y = point
        return self.x <= x <= self.x + self.width and self.y <= y <= self.y + self.height


@dataclass(frozen=True)
class Bar:
    identity: tuple
    start: float
    duration: float
    easein: float
    easeout: float
    segment: int = 0


@dataclass(frozen=True)
class Entry:
    kind: str
    rect: Rect
    section: object = None
    row: object = None
    layer: object = None
    layer_kind: str = ''
    bars: tuple[Bar, ...] = ()
    keys: tuple[float, ...] = ()
    has_layers: bool = False
    summary: tuple[float, float] | None = None
    group_bars: tuple = ()


@dataclass(frozen=True)
class Layout:
    entries: tuple[Entry, ...]
    label_width: float
    width: float
    first: float
    scale: float
    ruler_top: float = 0

    def frame(self, x):
        return round(self.first + (x - self.label_width) / self.scale)


@dataclass(frozen=True)
class Hit:
    kind: str
    section: object = None
    row: object = None
    layer: object = None
    layer_kind: str = ''
    key: object = None
    segment: int | None = None
    part: str | None = None
    frame: int | None = None
    bar: Bar | None = None
    group_bars: tuple = ()


def bar_geometry(label_width, first, scale, y, start, duration, easein, easeout):
    left = label_width + (start - first) * scale
    right = left + max(1, duration * scale)
    return (Rect(left, y + 7, right - left, 23),
            left + easein * scale if easein else min(left + 6, (left + right) / 2),
            left + (duration - easeout) * scale if easeout else max(right - 6, (left + right) / 2))


def hit_test(layout, point):
    x, y = point
    for entry in layout.entries:
        rect = entry.rect
        if not rect.contains(point):
            continue
        common = dict(section=entry.section, row=entry.row if entry.kind in ('row', 'group') else None, layer=entry.layer,
                      layer_kind=entry.layer_kind, frame=layout.frame(x))
        if entry.kind == 'header' and Rect(layout.label_width - 72, rect.y + 3, 64, 24).contains(point):
            return Hit('new_item', **common)
        if entry.kind == 'layer':
            if x <= rect.x + 32:
                return Hit('toggle_layer', **common)
            key = None
            if x >= layout.label_width and abs(y - (rect.y + rect.height / 2)) <= 6 and entry.keys:
                frame = min(entry.keys, key=lambda f: abs(layout.label_width + (f - layout.first) * layout.scale - x))
                if abs(layout.label_width + (frame - layout.first) * layout.scale - x) <= 6:
                    key = (entry.layer, frame)
            return Hit('layer', key=key, **common)
        if entry.kind == 'group':
            if entry.summary is not None and x >= layout.label_width:
                s0, s1 = entry.summary
                left = layout.label_width + (s0 - layout.first) * layout.scale
                right = max(left + 4, layout.label_width + (s1 - layout.first) * layout.scale)
                bar_h = max(12, rect.height - 6)
                if Rect(left, rect.y + (rect.height - bar_h) / 2, right - left, bar_h).contains(point):
                    return Hit('group_bar', part='body', group_bars=entry.group_bars, **common)
            return Hit(entry.kind, **common)
        if entry.kind != 'row':
            return Hit(entry.kind, **common)
        if x <= rect.x + 30 and entry.has_layers:
            return Hit('row_fold', **common)
        if x >= layout.label_width:
            for bar in entry.bars:
                bar_rect, easein, easeout = bar_geometry(layout.label_width, layout.first, layout.scale,
                                                           rect.y, bar.start, bar.duration, bar.easein, bar.easeout)
                left, right = bar_rect.x, bar_rect.x + bar_rect.width
                if not Rect(left - 5, bar_rect.y, bar_rect.width + 10, bar_rect.height).contains(point):
                    continue
                if abs(x - left) <= 4:
                    part = 'left'
                elif abs(x - right) <= 4:
                    part = 'right'
                elif y <= rect.y + 18 and abs(x - easein) <= 6:
                    part = 'easein'
                elif y <= rect.y + 18 and abs(x - easeout) <= 6:
                    part = 'easeout'
                else:
                    part = 'left' if abs(x - left) <= 6 else 'right' if abs(x - right) <= 6 else 'body'
                return Hit('bar', segment=bar.segment, part=part, bar=bar, **common)
        return Hit('background', **common)
    return None


@dataclass(frozen=True)
class Event:
    kind: str
    position: tuple[float, float] = (0, 0)
    button: str = ''
    buttons: frozenset[str] = frozenset()
    modifiers: frozenset[str] = frozenset()
    delta: float = 0


@dataclass(frozen=True)
class Command:
    kind: str
    args: tuple = ()


@dataclass(frozen=True)
class Context:
    layout: Layout
    threshold: float
    bars: frozenset = frozenset()
    keys: frozenset = frozenset()
    # rows and selected use timeline_model.batch_timing's keys and values.
    rows: tuple = ()
    selected: frozenset = frozenset()
    forbidden: frozenset = frozenset()
    view: tuple[float, float] = (0, 1)
    frame: float = 0
    pick_order: tuple = ()
    current_layer: object = None
    bar_selection: frozenset = frozenset()
    view_explicit: bool = True
    snap_targets: tuple[float, ...] = ()
    snap_enabled: bool = False
    action_spans: tuple[tuple[tuple, float], ...] = ()


@dataclass(frozen=True)
class Idle:
    pass


@dataclass(frozen=True)
class Pending:
    button: str
    origin: tuple
    hit: Hit | None
    action: str
    initial: Context
    moved: bool = False
    part: str = ''
    selected: frozenset = frozenset()
    pivot: float | None = None


@dataclass(frozen=True)
class Bars:
    button: str
    origin: tuple
    hit: Hit
    initial: Context
    part: str
    selected: frozenset
    pivot: float | None = None
    values: tuple = ()
    snap_frame: float | None = None


@dataclass(frozen=True)
class Keys:
    button: str
    origin: tuple
    hit: Hit
    initial: Context
    selected: frozenset
    delta: int = 0
    dragged: bool = False
    moved: bool = False


@dataclass(frozen=True)
class Band:
    button: str
    origin: tuple
    hit: Hit | None
    initial: Context
    kind: str = 'keys'


@dataclass(frozen=True)
class Scrub:
    button: str
    origin: tuple
    initial: Context


@dataclass(frozen=True)
class Navigate:
    button: str
    origin: tuple
    initial: Context
    dragged: bool = False


@dataclass(frozen=True)
class Splitter:
    button: str
    origin: tuple
    initial: Context


def _distance(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def cursor_for(state, layout, point):
    """Return a semantic cursor name for hover or active drag states."""
    if not isinstance(state, Idle):
        if isinstance(state, Splitter):
            return 'split_h'
        if isinstance(state, Bars) or (isinstance(state, Pending) and state.action == 'bar'):
            if state.part in ('left', 'right', 'scale'):
                return 'size_h'
            if state.part in ('easein', 'easeout'):
                return 'point'
            return 'closed_hand'
        if isinstance(state, Keys):
            return 'closed_hand'
        if isinstance(state, Navigate):
            return 'size_h' if state.button == 'right' else 'closed_hand'
        if isinstance(state, Scrub):
            return 'size_h'
        return 'arrow'
    x, y = point
    if abs(x - layout.label_width) <= 4:
        return 'split_h'
    if y < layout.ruler_top + 32 and x >= layout.label_width:
        return 'size_h'
    hit = hit_test(layout, point)
    if hit is None:
        return 'arrow'
    if hit.kind == 'bar':
        if hit.part in ('left', 'right'):
            return 'size_h'
        if hit.part in ('easein', 'easeout'):
            return 'point'
        return 'open_hand'
    if hit.kind == 'group_bar':
        return 'open_hand'
    if hit.kind == 'layer':
        if hit.key is not None or x < layout.label_width:
            return 'point'
        return 'arrow'
    if hit.kind in ('new_item', 'toggle_layer', 'row_fold', 'group', 'header'):
        return 'point'
    return 'arrow'


def _band_keys(layout, a, b):
    left, right = sorted((a[0], b[0]))
    top, bottom = sorted((a[1], b[1]))
    return frozenset((e.layer, f) for e in layout.entries if e.kind == 'layer'
                     for f in e.keys if left <= layout.label_width + (f - layout.first) * layout.scale <= right
                     and top <= e.rect.y + e.rect.height / 2 <= bottom)


def _band_bars(layout, a, b):
    left, right = sorted((a[0], b[0]))
    top, bottom = sorted((a[1], b[1]))
    found = set()
    for entry in layout.entries:
        if entry.kind != 'row':
            continue
        for bar in entry.bars:
            rect, _, _ = bar_geometry(layout.label_width, layout.first, layout.scale,
                                      entry.rect.y, bar.start, bar.duration, bar.easein, bar.easeout)
            if rect.x <= right and rect.x + rect.width >= left and rect.y <= bottom and rect.y + rect.height >= top:
                found.add(bar.identity)
    return frozenset(found)


def _cancel(state, position=None):
    if isinstance(state, Idle):
        return Idle(), ()
    if (isinstance(state, Keys) or isinstance(state, Pending) and state.action == 'layer') and position is not None:
        hit = hit_test(state.initial.layout, position)
        moved = state.moved
        if (not moved and _distance(state.origin, position) < state.initial.threshold and hit is not None
                and hit.kind == 'layer' and hit.layer == state.hit.layer):
            return Idle(), (Command('activate_layer', (hit.layer,)),)
    return Idle(), (Command('restore', (state.initial,)),)


def _snap_delta(state, raw_delta, snap_active):
    if not snap_active or state.part not in ('body', 'left', 'right'):
        return raw_delta, None
    targets = list(state.initial.snap_targets)
    rows = dict(state.initial.rows)
    if not rows or not state.selected:
        return raw_delta, None
    ref_id = state.hit.bar.identity if state.hit is not None and state.hit.bar is not None else None
    if ref_id not in state.selected:
        ref_id = min(state.selected, key=lambda k: rows[k[0]][k[1]][0])
    start, duration, _, _ = rows[ref_id[0]][ref_id[1]]
    end = start + duration
    if len(state.selected) == 1 and state.part in ('left', 'right'):
        spans = dict(state.initial.action_spans)
        span = spans.get(ref_id[0], 0.0)
        if span > 0:
            targets.append(end - span if state.part == 'left' else start + span)
    if not targets:
        return raw_delta, None
    tol = 6.0 / max(1e-6, state.initial.layout.scale)
    best_dist = tol + 1e-9
    best_delta = raw_delta
    best_frame = None
    probes = ((start + raw_delta, start), (end + raw_delta, end)) if state.part == 'body' else (
        ((start + raw_delta, start),) if state.part == 'left' else ((end + raw_delta, end),)
    )
    for moved, orig in probes:
        for target in targets:
            dist = abs(moved - target)
            if dist <= tol and dist < best_dist:
                best_dist = dist
                best_delta = target - orig
                best_frame = target
    return best_delta, best_frame


def transition(state, event, context):
    """Return the next state and ordered effects. Install state before applying effects."""
    if event.kind == 'home':
        return state, (Command('fit'),)
    if event.kind == 'wheel' and 'ctrl' in event.modifiers:
        return state, (Command('zoom', (event.position[0], 1.2 ** (event.delta / 120), context.view)),)
    if event.kind == 'wheel' and 'shift' in event.modifiers:
        return state, (Command('pan_wheel', (event.delta, context.view)),)
    if event.kind in ('double', 'context'):
        state, commands = _cancel(state)
        hit = hit_test(context.layout, event.position)
        if event.kind == 'context':
            return state, commands + (Command('menu', (event.position,)),)
        if event.button == 'left' and event.position[1] < context.layout.ruler_top + 32:
            return state, commands + (Command('fit'),)
        if event.button == 'left' and hit is not None and hit.key is not None:
            return state, commands + (Command('set_frame', (hit.key[1],)),)
        return state, commands
    if event.kind == 'lost':
        return _cancel(state, event.position)
    if event.kind in ('cancel', 'escape'):
        active = not isinstance(state, Idle)
        state, commands = _cancel(state)
        return state, commands + ((Command('clear_selection'),) if event.kind == 'escape' and not active else ())
    if event.kind == 'refresh':
        if event.button == 'invalid':
            return _cancel(state)
        if isinstance(state, Bars) or isinstance(state, Pending) and state.action == 'bar':
            rows = dict(context.rows)
            if any(key not in rows or index >= len(rows[key]) for key, index in state.selected):
                return _cancel(state)
            return state, (Command('rebind_timing', (state.selected,)),)
        return state, ()
    if event.kind == 'press':
        commands = ()
        if not isinstance(state, Idle):
            if event.button != state.button and state.button in event.buttons:
                return state, ()
            state, commands = _cancel(state, event.position)
            return state, commands + (Command('retry_press', (event,)),)
        hit = hit_test(context.layout, event.position)
        x, y = event.position
        if event.button == 'left' and abs(x - context.layout.label_width) <= 4:
            return Splitter('left', event.position, context), commands
        if event.button == 'left' and y < context.layout.ruler_top + 32 and x >= context.layout.label_width:
            return Scrub('left', event.position, context), commands + (Command('queue_frame', (context.layout.frame(x),)),)
        if event.button == 'middle' and 'shift' in event.modifiers:
            if hit is None or hit.kind != 'bar':
                return Idle(), commands
            selected = context.selected if hit.bar.identity in context.bars and len(context.selected) > 1 else frozenset((hit.bar.identity,))
            rows = dict(context.rows)
            starts = [rows[k][i][0] for k, i in selected]
            ends = [rows[k][i][0] + rows[k][i][1] for k, i in selected]
            frame = context.layout.first + (x - context.layout.label_width) / context.layout.scale
            pivot = min(starts) if frame >= (min(starts) + max(ends)) / 2 else max(ends)
            part = 'scale' if len(selected) > 1 else ('right' if pivot == min(starts) else 'left')
            return Pending('middle', event.position, hit, 'bar', context, part=part, selected=selected, pivot=pivot if part == 'scale' else None), commands + (Command('clear_keys'),)
        if event.button in ('right', 'middle'):
            return Navigate(event.button, event.position, context), commands
        if event.button != 'left':
            return Idle(), commands
        if hit is None:
            if x >= context.layout.label_width and y >= context.layout.ruler_top + 32:
                return Pending('left', event.position, None, 'bars_band', context), commands + (Command('clear_selection'),)
            return Idle(), commands + (Command('clear_selection'),)
        if hit.kind == 'layer':
            if x < context.layout.label_width:
                return Pending('left', event.position, hit, 'layer', context), commands + (Command('highlight_layer', (hit.layer,)),)
            if 'alt' in event.modifiers:
                return Pending('left', event.position, hit, 'add_key', context), commands + (Command('highlight_layer', (hit.layer,)),)
            if hit.key is not None:
                if 'ctrl' in event.modifiers:
                    return Pending('left', event.position, hit, 'layer', context), commands + (Command('toggle_key', (hit.key,)), Command('highlight_layer', (hit.layer,)))
                selected = context.keys if hit.key in context.keys else frozenset((hit.key,))
                return Keys('left', event.position, hit, context, selected), commands + (Command('select_keys', (selected,)), Command('highlight_layer', (hit.layer,)))
            return Pending('left', event.position, hit, 'layer', context), commands + (Command('clear_selection'), Command('highlight_layer', (hit.layer,)))
        if hit.kind == 'group_bar' and hit.group_bars:
            return Pending('left', event.position, hit, 'bar', context, part='body',
                           selected=frozenset(hit.group_bars)), commands + (Command('clear_keys'),)
        if hit.kind == 'bar':
            if 'ctrl' in event.modifiers:
                return Idle(), commands + (Command('toggle_bar', (hit,)),)
            selected = context.selected if hit.bar.identity in context.bars and hit.part not in ('easein', 'easeout') else frozenset((hit.bar.identity,))
            return Pending('left', event.position, hit, 'bar', context, part=hit.part, selected=selected), commands + (Command('select_bar', (hit,)),)
        if hit.kind == 'background':
            if x >= context.layout.label_width:
                return Pending('left', event.position, hit, 'bars_band', context), commands + (Command('clear_selection'),)
            return Idle(), commands + (Command('select_row', (hit,)),)
        return Idle(), commands + (Command(hit.kind, (hit,)),)
    if isinstance(state, Idle):
        return state, ()
    if event.kind == 'move':
        if state.button not in event.buttons:
            return _cancel(state, event.position)
        x, y = event.position
        if isinstance(state, Pending):
            if state.action == 'bar' and _distance(state.origin, event.position) >= state.initial.threshold:
                drag = Bars(state.button, state.origin, state.hit, state.initial, state.part, state.selected, state.pivot)
                return transition(drag, event, context)
            if state.action == 'layer' and state.hit.key is None and state.origin[0] >= state.initial.layout.label_width and _distance(state.origin, event.position) >= state.initial.threshold:
                return Band(state.button, state.origin, state.hit, state.initial, kind='keys'), (Command('select_keys', (_band_keys(state.initial.layout, state.origin, event.position),)),)
            if state.action == 'bars_band' and _distance(state.origin, event.position) >= state.initial.threshold:
                return Band(state.button, state.origin, state.hit, state.initial, kind='bars'), (Command('select_bars', (_band_bars(state.initial.layout, state.origin, event.position), False)),)
            return replace(state, moved=state.moved or _distance(state.origin, event.position) >= state.initial.threshold), ()
        if isinstance(state, Bars):
            raw_delta = (x - state.origin[0]) / state.initial.layout.scale
            snap_active = state.initial.snap_enabled ^ ('alt' in event.modifiers)
            delta, snap_frame = _snap_delta(state, raw_delta, snap_active)
            values = batch_timing(dict(state.initial.rows), state.selected, state.part, delta, state.pivot)
            state = replace(state, values=tuple(values.items()), snap_frame=snap_frame)
            return state, (Command('preview_timing', (values,)),)
        if isinstance(state, Keys):
            dragged = state.dragged or _distance(state.origin, event.position) >= state.initial.threshold
            delta = round((x - state.origin[0]) / state.initial.layout.scale) if dragged else 0
            while delta and delta in state.initial.forbidden:
                delta += -1 if delta > 0 else 1
            state = replace(state, delta=delta, dragged=dragged,
                            moved=state.moved or _distance(state.origin, event.position) >= state.initial.threshold)
            return state, (Command('preview_keys', (state.selected, delta)),)
        if isinstance(state, Band):
            if state.kind == 'bars':
                return state, (Command('select_bars', (_band_bars(state.initial.layout, state.origin, event.position), False)),)
            return state, (Command('select_keys', (_band_keys(state.initial.layout, state.origin, event.position),)),)
        if isinstance(state, Scrub):
            return state, (Command('queue_frame', (state.initial.layout.frame(x),)),)
        if isinstance(state, Splitter):
            width = min(max(120, round(x)), max(120, state.initial.layout.width - 160))
            return state, (Command('splitter', (width,)),)
        if isinstance(state, Navigate):
            dragged = state.dragged or _distance(state.origin, event.position) >= state.initial.threshold
            state = replace(state, dragged=dragged)
            if not dragged:
                return state, ()
            dx = x - state.origin[0]
            if state.button == 'right':
                return state, (Command('zoom', (state.origin[0], math.exp(max(-20, min(20, dx / 150))), state.initial.view)),)
            return state, (Command('pan', (dx, state.initial.view)),)
    if event.kind == 'release' and event.button == state.button:
        commands = ()
        if isinstance(state, Pending):
            if state.action == 'bar':
                if state.hit is not None and state.hit.kind == 'group_bar':
                    return Idle(), ()
                return Idle(), ((Command('click_bar', (state.hit,)),) if state.button == 'left' else ())
            if state.action == 'bars_band':
                return Idle(), ()
            if state.action == 'add_key':
                commands = (Command('add_key', (state.hit.layer, state.hit.layer_kind, state.hit.frame)),)
            commands += (Command('activate_layer', (state.hit.layer,)),)
        elif isinstance(state, Bars):
            rows = dict(state.initial.rows)
            values = dict(state.values)
            if values and any(rows[k][i] != v for (k, i), v in values.items()):
                commands = (Command('commit_timing', (state.part, values)),)
            elif state.button == 'left':
                commands = (Command('click_bar', (state.hit,)),)
        elif isinstance(state, Keys):
            if state.delta:
                commands = (Command('commit_keys', (state.selected, state.delta)),)
            elif not state.dragged:
                commands = (Command('select_keys', (frozenset((state.hit.key,)),)),)
            commands += (Command('activate_layer', (state.hit.layer,)),)
        elif isinstance(state, Band):
            if state.kind == 'bars':
                commands = (Command('select_bars', (_band_bars(state.initial.layout, state.origin, event.position), True)),)
            else:
                commands = (Command('select_keys', (_band_keys(state.initial.layout, state.origin, event.position),)), Command('activate_layer', (state.hit.layer,)))
        elif isinstance(state, Scrub):
            commands = (Command('flush_frame', (state.initial.layout.frame(event.position[0]),)),)
        elif isinstance(state, Navigate) and state.button == 'right' and not state.dragged and _distance(state.origin, event.position) < state.initial.threshold:
            commands = (Command('menu', (event.position,)),)
        return Idle(), commands
    return state, ()
