from dataclasses import dataclass, field
import math
from .errors import CookError
from .motion import MotionSnapshot, check_shear, read_motion, sample_op, xform_attributes


# Row layers hold both full and trimmed USD samples.
CACHE_BYTES = 96 * 1024 * 1024
SAMPLE_BYTES = 256
ENTRY_BYTES = 512


@dataclass(frozen=True)
class PatchKey:
    rows: tuple
    first: int
    last: int
    fps: float
    curves: tuple
    input_keys: tuple | None
    curve_order: tuple


@dataclass
class RetimeCache:
    node_id: int
    signature: tuple | None
    entries: dict = field(default_factory=dict)
    patch_key: PatchKey | None = None
    patch: object = None
    stats: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Segment:
    start: float
    duration: float
    u0: float
    u1: float
    ease_in: float = 0.0
    ease_out: float = 0.0
    reverse: bool = False
    stagger: float = 0.0

    def __post_init__(self):
        if not all(math.isfinite(n) for n in (self.start, self.duration, self.u0, self.u1, self.ease_in, self.ease_out)):
            raise CookError('timing_finite')
        if self.duration <= 0 or min(self.ease_in, self.ease_out) < 0 or not 0 <= self.u0 < self.u1 <= 1:
            raise CookError('timing_positive')
        if self.ease_in + self.ease_out > self.duration:
            raise CookError('ease_exceeds_duration')


@dataclass(frozen=True)
class Row:
    paths: tuple[str, ...]
    start: float
    duration: float
    ease_in: float = 0.0
    ease_out: float = 0.0
    reverse: bool = False
    pre_hold: bool = True
    post_hold: bool = True
    stagger: float = 0.0
    explicit_paths: frozenset[str] | None = None
    segments: tuple[Segment, ...] = ()
    index: int = field(default=0, compare=False)
    target: str = field(default='', compare=False)
    warning: str = field(default='', compare=False)
    _validate: bool = field(default=True, compare=False, repr=False)

    def __post_init__(self):
        if self._validate:
            self.validate()

    def validate(self):
        if self.segments:
            if not math.isfinite(self.stagger):
                raise CookError('timing_finite')
            for left, right in zip(self.segments, self.segments[1:]):
                if left.start + left.duration > right.start or abs(left.u1 - right.u0) > 1e-9:
                    raise CookError('segments_order', message='Segments must be ordered and u-adjacent')
            return
        numbers = (self.start, self.duration, self.ease_in, self.ease_out, self.stagger)
        if not all(math.isfinite(n) for n in numbers):
            raise CookError('timing_finite')
        if self.duration <= 0 or min(self.ease_in, self.ease_out) < 0:
            raise CookError('timing_positive')
        if self.ease_in + self.ease_out > self.duration:
            raise CookError('ease_exceeds_duration')


def progress(frame, row, index=0):
    """Integrate a linear speed ramp at each end, preserving total duration."""
    t = min(max(frame - row.start - index * row.stagger, 0.0), row.duration)
    area = row.duration - (row.ease_in + row.ease_out) / 2
    if row.ease_in and t < row.ease_in:
        u = t * t / (2 * row.ease_in * area)
    elif row.ease_out and t > row.duration - row.ease_out:
        u = 1 - (row.duration - t) ** 2 / (2 * row.ease_out * area)
    else:
        u = (t - row.ease_in / 2) / area
    return 1 - u if row.reverse else u


def mapped_progress(frame, row, index=0):
    if not row.segments:
        start, end = row.start + index * row.stagger, row.start + index * row.stagger + row.duration
        if (frame < start and not row.pre_hold) or (frame > end and not row.post_hold):
            return None
        return progress(frame, row, index)
    t = frame - index * row.stagger
    segments = row.segments
    if t < segments[0].start and not row.pre_hold:
        return None
    if t > segments[-1].start + segments[-1].duration and not row.post_hold:
        return None
    u = segments[0].u0
    for segment in segments:
        if t < segment.start:
            break
        u = segment.u0 + (segment.u1 - segment.u0) * progress(t, segment)
        if t <= segment.start + segment.duration:
            break
    return 1 - u if row.reverse else u



def action_range(source, paths):
    snapshot = source if isinstance(source, MotionSnapshot) else read_motion(source, paths)
    times = [time for path in paths if path in snapshot.prims
             for attr in snapshot.prims[path].attributes.values() if len(attr.times) > 1
             for time in attr.times]
    return (min(times), max(times)) if times else (0.0, 0.0)


def animated_groups(source, paths):
    from pxr import Sdf
    snapshot = source if isinstance(source, MotionSnapshot) else read_motion(source, paths)
    matched = set(paths)
    groups = {}
    for path in snapshot.scene_order:
        prim = snapshot.prims.get(path)
        if path not in matched or prim is None or not any(len(attr.times) > 1 for attr in prim.attributes.values()):
            continue
        parent = Sdf.Path(path).GetParentPath()
        while parent != Sdf.Path.absoluteRootPath and str(parent) not in groups:
            parent = parent.GetParentPath()
        groups[path] = groups.get(str(parent), path)
    return groups


def motion_window(sequences):
    """Return the inclusive sample window shared by all written attributes."""
    import numpy as np
    from pxr import Vt

    changes = None
    for values in sequences:
        quaternion = hasattr(values[0], 'GetImaginary')
        array_type = getattr(Vt, type(values[0]).__name__ + 'Array', None)
        if array_type is not None and type(values[0]).__module__ == 'pxr.Gf':
            samples = np.asarray(array_type(values), dtype=float).reshape(len(values), -1)
        else:
            samples = np.asarray(values, dtype=float).reshape(len(values), -1)
        if quaternion:
            signs = np.sum(samples[1:] * samples[:-1], axis=1) < 0
            differences = samples[1:] - np.where(signs[:, None], -samples[:-1], samples[:-1])
        else:
            differences = np.diff(samples, axis=0)
        changed = np.any(np.abs(differences) > 1e-12, axis=1)
        changes = changed if changes is None else changes | changed
    indices = np.flatnonzero(changes)
    return (int(indices[0]), int(indices[-1]) + 1) if len(indices) else (0, 0)



def retime_layer(stage, rows, first, last, fps, curves=None, *, trim=True, cache=None, input_keys=None, cache_stats=None):
    """Read the current input and return only changed xform samples as an Sdf layer."""
    from pxr import Sdf
    if first > last or fps <= 0:
        raise CookError('output_range')
    paths = set(curves or ())
    paths.update(path for row in rows for path in row.paths)
    snapshot = stage if isinstance(stage, MotionSnapshot) else read_motion(stage, paths)
    owners = {}
    for index, row in enumerate(rows):
        for path in row.paths:
            prim = snapshot.prims.get(path)
            if not prim or not prim.active:
                raise CookError('missing_target', paths=(path,), path=path, row_index=row.index or None)
            if prim.instance_proxy:
                raise CookError('instance_proxy', paths=(path,), path=path, row_index=row.index or None)
            priority = (row.explicit_paths is None or path in row.explicit_paths, index)
            if path not in owners or priority > owners[path]:
                owners[path] = priority
    curves = curves or {}
    curves = {path: tuple(values) for path, values in curves.items()}
    patch = Sdf.Layer.CreateAnonymous('mmv2-retime.usda')
    patch.timeCodesPerSecond = snapshot.tcps
    if not rows and not curves:
        if cache is not None:
            cache.clear()
        return patch
    rate = snapshot.tcps / fps
    frames = range(first, last + 1)
    order = {path: i for i, path in enumerate(snapshot.scene_order)}
    written = {}
    trimmed = Sdf.Layer.CreateAnonymous('mmv2-retime.usda')
    trimmed.timeCodesPerSecond = snapshot.tcps
    entries = {} if cache is None else cache
    next_entries = {}
    path_keys = {}
    with Sdf.ChangeBlock():
        for row_index, row in enumerate(rows):
            paths = tuple(path for path in sorted(row.paths, key=order.__getitem__)
                          if owners[path][1] == row_index)
            key = (row, paths, first, last, fps, tuple((path, curves.get(path)) for path in paths),
                   tuple((path, input_keys[path]) for path in row.paths) if input_keys is not None else None)
            path_keys.update((path, key) for path in paths)
            entry = entries.get(key)
            if entry is None:
                row_written = {}
                a, b = action_range(snapshot, row.paths)
                groups = animated_groups(snapshot, row.paths)
                indices = {path: i for i, path in enumerate(dict.fromkeys(groups.values()))}
                for path in paths:
                    prim = snapshot.prims[path]
                    if not prim.xformable:
                        continue
                    index = indices[groups[path]] if path in groups else 0
                    animated = [attr for attr in prim.attributes.values() if len(attr.times) > 1]
                    times = []
                    if animated:
                        for frame in curves.get(path, frames):
                            u = mapped_progress(frame, row, index)
                            times.append(frame * rate if u is None else a + (b - a) * u)
                    for attr in animated:
                        samples = dict(zip((frame * rate for frame in frames),
                                           sample_op(snapshot, path, attr.name, times)))
                        row_written.setdefault(path, []).append((attr.name, attr.type_name, samples))
                full_row = Sdf.Layer.CreateAnonymous('mmv2-row.usda')
                trimmed_row = Sdf.Layer.CreateAnonymous('mmv2-row-trimmed.usda')
                count = 0
                for path, attributes in row_written.items():
                    times = sorted(attributes[0][2])
                    if times:
                        sequences = [[samples[t] for t in times] for _, _, samples in attributes]
                        start, end = motion_window(sequences)
                    else:
                        start, end = 0, -1
                    for name, type_name, samples in attributes:
                        full_spec = Sdf.AttributeSpec(Sdf.CreatePrimInLayer(full_row, path), name, type_name)
                        trim_spec = Sdf.AttributeSpec(Sdf.CreatePrimInLayer(trimmed_row, path), name, type_name)
                        for time, value in samples.items():
                            full_row.SetTimeSample(full_spec.path, time, value)
                        for time in times[start:end + 1]:
                            trimmed_row.SetTimeSample(trim_spec.path, time, samples[time])
                        count += len(samples)
                entry = (full_row, trimmed_row, tuple((path, tuple(name for name, _, _ in attrs))
                                                       for path, attrs in row_written.items()), count)
            next_entries[key] = entry
            full_row, trimmed_row, specs, _ = entry
            for path, names in specs:
                Sdf.CreatePrimInLayer(patch, path)
                Sdf.CreatePrimInLayer(trimmed, path)
                for name in names:
                    attr_path = Sdf.Path(path).AppendProperty(name)
                    Sdf.CopySpec(full_row, attr_path, patch, attr_path)
                    Sdf.CopySpec(trimmed_row, attr_path, trimmed, attr_path)

        for path in curves.keys() - owners.keys():
            path_keys[path] = ('curve', curves[path])
            prim = snapshot.prims.get(path)
            if prim and prim.instance_proxy:
                raise CookError('instance_proxy', paths=(path,), path=path)
            for attr in prim.attributes.values() if prim else ():
                if len(attr.times) <= 1:
                    continue
                spec = Sdf.AttributeSpec(Sdf.CreatePrimInLayer(patch, path),
                                         attr.name, attr.type_name)
                times = [mapped * rate for mapped in curves[path]]
                samples = dict(zip((frame * rate for frame in frames), sample_op(snapshot, path, attr.name, times)))
                written.setdefault(path, []).append((attr.name, attr.type_name, samples))
                for time, value in samples.items():
                    patch.SetTimeSample(spec.path, time, value)

    output_times = {frame * rate for frame in frames}
    checks = []
    for path in sorted(owners.keys() | curves.keys(), key=order.__getitem__):
        prim = snapshot.prims.get(path)
        if not prim or not prim.xformable:
            continue
        check_times = set(output_times)
        dependencies = []
        ancestor_path = Sdf.Path(path)
        while ancestor_path != Sdf.Path.absoluteRootPath:
            ancestor = snapshot.prims.get(str(ancestor_path))
            if ancestor is None:
                break
            dependencies.append((ancestor.path, path_keys.get(ancestor.path),
                                 input_keys[ancestor.path] if input_keys is not None else None))
            for attr in ancestor.attributes.values():
                check_times.update(attr.times)
            if ancestor.reset:
                break
            ancestor_path = ancestor_path.GetParentPath()
        check_key = ('shear', path, first, last, fps, tuple(dependencies))
        if check_key not in entries:
            checks.append((path, tuple(sorted(check_times))))
        next_entries[check_key] = True
    check_shear(snapshot, patch, checks)
    if trim:
        with Sdf.ChangeBlock():
            for path, attributes in written.items():
                times = sorted(attributes[0][2])
                if times:
                    sequences = [[samples[t] for t in times] for _, _, samples in attributes]
                    start, end = motion_window(sequences)
                    times = times[start:end + 1]
                prim = Sdf.CreatePrimInLayer(trimmed, path)
                for name, type_name, samples in attributes:
                    spec = Sdf.AttributeSpec(prim, name, type_name)
                    for time in times:
                        trimmed.SetTimeSample(spec.path, time, samples[time])
        result = trimmed
    else:
        result = patch
    if cache is not None:
        count = (sum(entry[3] for entry in next_entries.values() if entry is not True)
                 + sum(len(samples) for attributes in written.values() for _, _, samples in attributes))
        # Keep survivors in their previous recency order; newly computed entries are newest.
        ordered = {key: next_entries[key] for key in cache if key in next_entries}
        ordered.update((key, value) for key, value in next_entries.items() if key not in ordered)
        sizes = {key: ENTRY_BYTES + len(repr(key).encode('utf-8')) +
                 (0 if entry is True else entry[3] * SAMPLE_BYTES)
                 for key, entry in ordered.items()}
        patch_bytes = count * (SAMPLE_BYTES // 2)
        patch_cached = patch_bytes <= CACHE_BYTES
        total = sum(sizes.values()) + (patch_bytes if patch_cached else 0)
        evicted, skipped = 0, int(not patch_cached)
        for key in tuple(ordered):
            if sizes[key] > CACHE_BYTES:
                total -= sizes[key]
                del ordered[key]
                if key in cache:
                    evicted += 1
                else:
                    skipped += 1
        for key in tuple(ordered):
            if total <= CACHE_BYTES and len(ordered) <= 1024:
                break
            total -= sizes[key]
            del ordered[key]
            if key in cache:
                evicted += 1
            else:
                skipped += 1
        cache.clear()
        cache.update(ordered)
        if cache_stats is not None:
            cache_stats.update(evicted=evicted, skipped=skipped, bytes=total,
                               entries=len(ordered), samples=count, patch_cached=patch_cached)
    return result
