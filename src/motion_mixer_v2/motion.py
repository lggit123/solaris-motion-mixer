"""Read composed motion once and sample it consistently across nodes."""
from bisect import bisect_left
from dataclasses import dataclass, field
import hashlib
from types import MappingProxyType

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, Vt


@dataclass(frozen=True)
class MotionAttribute:
    name: str
    type_name: object
    times: tuple
    _values: object = field(repr=False)
    _default: object = field(repr=False)
    _attr: object = field(repr=False, compare=False)

    @property
    def values(self):
        return tuple(_copy_value(value) for value in self._values)

    @property
    def default(self):
        return _copy_value(self._default)


@dataclass(frozen=True)
class MotionPrim:
    path: str
    type_name: str
    active: bool
    instance_proxy: bool
    traversable: bool
    xformable: bool
    reset: bool
    order: tuple
    attributes: object
    attribute_names: frozenset
    _ops: tuple = field(repr=False, compare=False)
    _xf: object = field(repr=False, compare=False)
    _matrix_times: tuple = field(repr=False, compare=False)


@dataclass(frozen=True)
class MotionSnapshot:
    _settings: tuple = field(repr=False)
    scene_order: tuple
    prims: object
    cacheable: bool
    _stage: object = field(repr=False, compare=False)

    @property
    def settings(self):
        tcps, interpolation, mask, rules, muted, context, fallbacks = self._settings
        return (tcps, interpolation, Usd.StagePopulationMask(mask.GetPaths()), Usd.StageLoadRules(rules),
                muted, type(context)(context), {key: list(value) for key, value in fallbacks.items()})

    @property
    def tcps(self):
        return self._settings[0]

    @property
    def interpolation(self):
        return self._settings[1]

    def digest(self, paths):
        digest = hashlib.sha256()
        paths = set(paths)
        digest.update(repr((*self._settings[:-1], sorted(self._settings[-1].items()))).encode())
        digest.update(repr(tuple(path for path in self.scene_order if path in paths)).encode())
        for path in sorted(paths):
            prim = self.prims.get(path)
            if prim is None:
                digest.update(repr((path, None)).encode())
                continue
            attributes = tuple((name, str(attr.type_name), attr.times,
                                attr._values if isinstance(attr._values, tuple) else
                                hashlib.sha256(memoryview(np.asarray(attr._values))).digest(), attr._default)
                               for name, attr in prim.attributes.items())
            reserved = tuple(sorted(name for name in prim.attribute_names
                                    if name.startswith(('xformOp:transform:mmv2FinalPose',
                                                        'xformOp:translate:mmv2FinalPose',
                                                        'xformOp:orient:mmv2FinalPose',
                                                        'xformOp:scale:mmv2FinalPose'))))
            digest.update(repr((path, prim.type_name, prim.active, prim.instance_proxy,
                                prim.traversable, prim.xformable, prim.reset, prim.order, attributes, reserved)).encode())
        return digest.digest()


def _copy_value(value):
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    return type(value)(value)


def _snapshot_values(values):
    if values and all(value is not None for value in values):
        array_type = getattr(Vt, type(values[0]).__name__ + 'Array', None)
        if array_type is not None and type(values[0]).__module__ == 'pxr.Gf':
            return array_type(values)
    return tuple(values)


def _authored_values(attr, times, resolve, has_clips):
    if times and not has_clips and resolve.GetSource() == Usd.ResolveInfoSourceTimeSamples:
        for spec, offset in attr.GetPropertyStackWithLayerOffsets():
            if spec.HasInfo('timeSamples'):
                samples = spec.GetInfo('timeSamples')
                mapped = {offset * time: value for time, value in samples.items()}
                if (spec.typeName == attr.GetTypeName() and tuple(sorted(mapped)) == times
                        and not any(isinstance(value, Sdf.ValueBlock) for value in mapped.values())):
                    return [mapped[time] for time in times]
                break
            if spec.HasInfo('default') or spec.HasInfo('spline'):
                break
    return [attr.Get(t) for t in times]


def read_motion(stage, paths, *, ancestors=True, all_xformables=False):
    requested = set(map(str, paths))
    if ancestors:
        for path in tuple(requested):
            sdf_path = Sdf.Path(path)
            if not sdf_path or sdf_path == Sdf.Path.absoluteRootPath:
                continue
            parent = sdf_path.GetParentPath()
            while parent and parent != Sdf.Path.absoluteRootPath:
                requested.add(str(parent))
                parent = parent.GetParentPath()
    settings = (stage.GetTimeCodesPerSecond(), stage.GetInterpolationType(),
                stage.GetPopulationMask(), stage.GetLoadRules(), tuple(stage.GetMutedLayers()),
                stage.GetPathResolverContext(), Usd.Stage.GetGlobalVariantFallbacks())
    cacheable = True
    for layer in stage.GetLayerStack():
        if layer == stage.GetRootLayer():
            break
        if layer.rootPrims:
            cacheable = False
            break
    prims = {}
    unsafe_paths = set()
    scene_order = []
    for prim in stage.Traverse(Usd.TraverseInstanceProxies(Usd.PrimAllPrimsPredicate)):
        path = str(prim.GetPath())
        scene_order.append(path)
        xf = UsdGeom.Xformable(prim)
        if path not in requested and not all_xformables:
            continue
        if prim.HasAuthoredMetadata('clips'):
            unsafe_paths.add(path)
        clip_ancestor = prim
        while clip_ancestor and not clip_ancestor.IsPseudoRoot() and not clip_ancestor.HasAuthoredMetadata('clips'):
            clip_ancestor = clip_ancestor.GetParent()
        has_clips = bool(clip_ancestor and not clip_ancestor.IsPseudoRoot())
        attrs = {}
        ops = tuple(xf.GetOrderedXformOps()) if xf else ()
        for op in ops:
            attr = op.GetAttr()
            name = attr.GetName()
            if name in attrs:
                continue
            resolve = attr.GetResolveInfo()
            if attr.HasSpline() or resolve.GetSource() == Usd.ResolveInfoSourceValueClips:
                unsafe_paths.add(path)
            times = tuple(attr.GetTimeSamples())
            attrs[name] = MotionAttribute(name, attr.GetTypeName(), times,
                                           _snapshot_values(_authored_values(attr, times, resolve, has_clips)), attr.Get(), attr)
        prims[path] = MotionPrim(path, prim.GetTypeName(), prim.IsActive(), prim.IsInstanceProxy(),
                                 prim.IsActive() and prim.IsDefined() and prim.IsLoaded() and not prim.IsAbstract(),
                                 bool(xf), bool(xf and xf.GetResetXformStack()),
                                 tuple(xf.GetXformOpOrderAttr().Get() or ()) if xf else (),
                                 MappingProxyType(attrs), frozenset(prim.GetPropertyNames()) if xf else frozenset(), ops, xf,
                                 tuple(attr.times for attr in attrs.values() if attr.type_name == Sdf.ValueTypeNames.Matrix4d))
    if all_xformables and unsafe_paths:
        for prim in prims.values():
            if prim.xformable and prim.traversable:
                parent = Sdf.Path(prim.path)
                while parent != Sdf.Path.absoluteRootPath:
                    requested.add(str(parent))
                    parent = parent.GetParentPath()
    cacheable = cacheable and not unsafe_paths.intersection(requested)
    return MotionSnapshot(settings, tuple(scene_order), MappingProxyType(prims), cacheable, stage)


def inactive_xform_digest(stage, paths):
    digest = hashlib.sha256()
    safe = True
    for path in sorted(paths):
        prim = stage.GetPrimAtPath(path)
        if not prim:
            continue
        xf = UsdGeom.Xformable(prim)
        if not xf:
            continue
        ordered = {op.GetAttr().GetName() for op in xf.GetOrderedXformOps()}
        for name in sorted(prim.GetPropertyNames()):
            if not name.startswith('xformOp:') or name in ordered:
                continue
            attr = prim.GetAttribute(name)
            if not attr:
                safe = False
                continue
            if attr.HasSpline() or attr.GetResolveInfo().GetSource() == Usd.ResolveInfoSourceValueClips:
                safe = False
            times = tuple(attr.GetTimeSamples())
            values = _snapshot_values([attr.Get(t) for t in times])
            digest.update(repr((path, name, str(attr.GetTypeName()), times, values, attr.Get())).encode())
    return digest.digest(), safe


def sample_op(snapshot, path, attr_name, times):
    attr = snapshot.prims[path].attributes[attr_name]
    unique_times = dict.fromkeys(times)
    if attr.type_name != Sdf.ValueTypeNames.Matrix4d or snapshot._settings[1] == Usd.InterpolationTypeHeld:
        authored = {time: i for i, time in enumerate(attr.times)}
        data = attr._values
        get = (lambda i: _copy_value(data[i])) if isinstance(data, tuple) else data.__getitem__
        values = {t: get(authored[t]) if t in authored else attr._attr.Get(float(t))
                  for t in unique_times}
        return [values[t] for t in times]
    decomposed = {}

    def parts(index):
        if index not in decomposed:
            matrix = np.asarray(attr._values[index])
            u, _, vh = np.linalg.svd(matrix[:3, :3])
            rotation = u @ vh
            if np.linalg.det(rotation) < 0:
                u[:, -1] *= -1
                rotation = u @ vh
            stretch = matrix[:3, :3] @ rotation.T
            quat = Gf.Matrix3d(*rotation.ravel()).ExtractRotation().GetQuat()
            decomposed[index] = (matrix, stretch, quat)
        return decomposed[index]

    values = {}
    for time in unique_times:
        i = bisect_left(attr.times, time)
        if i < len(attr.times) and attr.times[i] == time:
            values[time] = (_copy_value(attr._values[i]) if isinstance(attr._values, tuple)
                            else attr._values[i])
            continue
        if i == 0 or i == len(attr.times):
            values[time] = attr._attr.Get(float(time))
            continue
        left, right = attr.times[i - 1], attr.times[i]
        a, stretch_a, q_a = parts(i - 1)
        b, stretch_b, q_b = parts(i)
        if Gf.Dot(q_a, q_b) < 0:
            q_b = -q_b
        alpha = (time - left) / (right - left)
        rotation = np.asarray(Gf.Matrix3d().SetRotate(Gf.Slerp(alpha, q_a, q_b)))
        result = (1 - alpha) * a + alpha * b
        result[:3, :3] = ((1 - alpha) * stretch_a + alpha * stretch_b) @ rotation
        values[time] = Gf.Matrix4d(*result.ravel())
    return [values[t] for t in times]


def local_matrix(snapshot, path, time):
    prim = snapshot.prims[path]
    if not prim._matrix_times or snapshot._settings[1] == Usd.InterpolationTypeHeld:
        return prim._xf.GetLocalTransformation(Usd.TimeCode(time))
    if not any(0 < (i := bisect_left(times, time)) < len(times) and times[i] != time
               for times in prim._matrix_times):
        return prim._xf.GetLocalTransformation(Usd.TimeCode(time))
    result = Gf.Matrix4d(1)
    for op in prim._ops:
        attr = prim.attributes[op.GetAttr().GetName()]
        i = bisect_left(attr.times, time)
        if (attr.type_name == Sdf.ValueTypeNames.Matrix4d
                and snapshot._settings[1] != Usd.InterpolationTypeHeld
                and 0 < i < len(attr.times) and attr.times[i] != time):
            transform = sample_op(snapshot, path, attr.name, (time,))[0]
            if op.IsInverseOp():
                transform = transform.GetInverse()
        else:
            transform = op.GetOpTransform(Usd.TimeCode(time))
        result = transform * result
    return result



def local_matrices(snapshot, path, times):
    prim = snapshot.prims[path]
    native = snapshot._settings[1] == Usd.InterpolationTypeHeld or all(
        not authored or all(time <= authored[0] or time >= authored[-1] or time in authored_set
                            for time in times)
        for authored in prim._matrix_times for authored_set in (set(authored),))
    if native:
        get = prim._xf.GetLocalTransformation
        return [get(float(time)) for time in times]
    return [local_matrix(snapshot, path, float(time)) for time in times]


def detach(snapshot):
    """Rebuild ordinary composed ops so another LOP can reuse its stage safely."""
    from dataclasses import replace
    from pxr import Vt

    layer = Sdf.Layer.CreateAnonymous('mmv2-motion.usda')
    layer.timeCodesPerSecond = snapshot.tcps
    with Sdf.ChangeBlock():
        for path, prim in snapshot.prims.items():
            if not prim.xformable:
                continue
            spec = Sdf.CreatePrimInLayer(layer, path)
            spec.specifier = Sdf.SpecifierDef
            spec.typeName = 'Xform'
            for attr in prim.attributes.values():
                prop = Sdf.AttributeSpec(spec, attr.name, attr.type_name)
                if attr._default is not None:
                    prop.default = attr._default
                for time, value in zip(attr.times, attr._values):
                    layer.SetTimeSample(prop.path, time, value if value is not None else Sdf.ValueBlock())
            order = Sdf.AttributeSpec(spec, 'xformOpOrder', Sdf.ValueTypeNames.TokenArray,
                                      Sdf.VariabilityUniform)
            order.default = Vt.TokenArray(prim.order)
    stage = Usd.Stage.Open(layer)
    stage.SetInterpolationType(snapshot._settings[1])
    prims = {}
    for path, prim in snapshot.prims.items():
        if not prim.xformable:
            prims[path] = prim
            continue
        xf = UsdGeom.Xformable(stage.GetPrimAtPath(path))
        attrs = {name: replace(attr, _attr=xf.GetPrim().GetAttribute(name))
                 for name, attr in prim.attributes.items()}
        prims[path] = replace(prim, attributes=MappingProxyType(attrs), _ops=tuple(xf.GetOrderedXformOps()), _xf=xf)
    return replace(snapshot, prims=MappingProxyType(prims), _stage=stage)


def xform_attributes(prim):
    from pxr import UsdGeom
    xf = UsdGeom.Xformable(prim)
    if not xf:
        return []
    return list({op.GetAttr().GetName(): op.GetAttr()
                 for op in xf.GetOrderedXformOps()}.values())



def check_shear(snapshot, patch, checks):
    """Keep the composed-stage check and optionally compare the snapshot calculation."""
    import os
    from pxr import Vt
    from .errors import CookError

    if not checks:
        return
    stage = snapshot._stage
    session = Sdf.Layer.CreateAnonymous('mmv2-retime-check.usda')
    if stage.GetSessionLayer():
        session.subLayerPaths.append(stage.GetSessionLayer().identifier)
    session.subLayerPaths.append(patch.identifier)
    output = Usd.Stage.OpenMasked(stage.GetRootLayer(), session, stage.GetPathResolverContext(),
                                  stage.GetPopulationMask(), Usd.Stage.LoadNone)
    output.MuteAndUnmuteLayers(stage.GetMutedLayers(), [])
    output.SetLoadRules(stage.GetLoadRules())
    output.SetInterpolationType(stage.GetInterpolationType())
    verify = os.environ.get('MMV2_VERIFY_SHEAR') == '1'
    output_snapshot = read_motion(output, [path for path, _ in checks]) if verify else None
    snapshot_locals = {}
    cache = UsdGeom.XformCache()
    for path, times in checks:
        prim = output.GetPrimAtPath(path)
        transforms = []
        snapshot_transforms = []
        for time in times:
            cache.SetTime(time)
            transforms.append(cache.GetLocalToWorldTransform(prim))
            if verify:
                result = Gf.Matrix4d(1)
                ancestor = Sdf.Path(path)
                while ancestor != Sdf.Path.absoluteRootPath:
                    item = output_snapshot.prims.get(str(ancestor))
                    if item is not None and item.xformable:
                        key = (item.path, time)
                        if key not in snapshot_locals:
                            snapshot_locals[key] = local_matrix(output_snapshot, item.path, time)
                        result = result * snapshot_locals[key]
                        if item.reset:
                            break
                    ancestor = ancestor.GetParentPath()
                snapshot_transforms.append(result)

        def has_shear(values):
            matrices = np.asarray(Vt.Matrix4dArray(values))
            basis = matrices[:, :3, :3]
            lengths = np.linalg.norm(basis, axis=2, keepdims=True)
            axes = np.divide(basis, lengths, out=np.zeros_like(basis), where=lengths != 0)
            products = axes @ axes.transpose(0, 2, 1)
            products[:, np.arange(3), np.arange(3)] = 0
            return np.max(np.abs(products)) > 1e-6

        composed = has_shear(transforms)
        if verify and has_shear(snapshot_transforms) != composed:
            raise AssertionError(f'Shear checks disagree for {path}')
        if composed:
            raise CookError('sheared_matrix', paths=(path,), path=path)
