from dataclasses import dataclass
import numpy as np
from pxr import Gf, Sdf, Vt
from .retime import motion_window
from .motion import MotionSnapshot, local_matrix, local_matrices, read_motion, sample_op
from .errors import CookError


@dataclass(frozen=True)
class PrimMotion:
    local: np.ndarray
    reference: np.ndarray
    animated: bool
    order: tuple[str, ...]
    baked_ops: tuple[tuple[str, object, tuple], ...]
    attribute_names: frozenset[str]
    instance_proxy: bool


@dataclass(frozen=True)
class XformInput:
    prims: dict[str, PrimMotion]
    time_codes_per_second: float


def validate_matrices(matrices, path):
    m = np.asarray(matrices)
    if (not np.isfinite(m).all() or np.max(np.abs(m[:, :3, 3])) > 1e-8
            or np.max(np.abs(m[:, 3, 3] - 1)) > 1e-8):
        raise CookError('invalid_matrix', paths=(path,), path=path)
    basis = m[:, :3, :3]
    scale = np.linalg.norm(basis, axis=2)
    if (np.any(np.min(scale, axis=1) <= 1e-8 * np.maximum(1, np.max(scale, axis=1)))
            or np.any(np.linalg.det(basis) <= 0)):
        raise CookError('degenerate_matrix', paths=(path,), path=path)
    axes = basis / scale[:, :, None]
    if np.max(np.abs(axes @ axes.transpose(0, 2, 1) - np.eye(3))) > 1e-6:
        raise CookError('sheared_matrix', paths=(path,), path=path)


def decompose_correction(matrices):
    scales = np.linalg.norm(matrices[:, :3, :3], axis=2)
    if np.any(scales <= 0) or np.any(np.linalg.det(matrices[:, :3, :3]) <= 0):
        return None
    rotations = matrices[:, :3, :3] / scales[:, :, None]
    unique, indices = np.unique(rotations.reshape(-1, 9), axis=0, return_inverse=True)
    quats = []
    rebuilt_rotations = []
    for rotation in unique:
        quat = Gf.Matrix3d(*rotation.ravel()).ExtractRotation().GetQuat().GetNormalized()
        quats.append(quat)
        rebuilt_rotations.append(np.asarray(Gf.Matrix3d().SetRotate(quat)))
    rebuilt = np.zeros_like(matrices)
    rebuilt[:, :3, :3] = scales[:, :, None] * np.asarray(rebuilt_rotations)[indices]
    rebuilt[:, 3, :3] = matrices[:, 3, :3]
    rebuilt[:, 3, 3] = 1
    errors = np.max(np.abs(rebuilt - matrices), axis=(1, 2))
    if np.any(errors > 1e-12 * np.maximum(1, np.max(np.abs(matrices), axis=(1, 2)))):
        return None
    sequence = []
    for index in indices:
        quat = quats[index]
        if sequence and Gf.Dot(sequence[-1], quat) < 0:
            quat = -quat
        sequence.append(quat)
    return matrices[:, 3, :3], sequence, scales


def read_xforms(stage, first, last, fps, *, base=True):
    """Detach composed transforms; non-base inputs retain only local animation."""
    if first > last or fps <= 0:
        raise CookError('output_range')
    snapshot = stage if isinstance(stage, MotionSnapshot) else read_motion(stage, (), all_xformables=True)
    rate = snapshot.tcps / fps
    times = np.arange(first, last + 1, dtype=float) * rate
    prims = {}
    for path in snapshot.scene_order:
        prim = snapshot.prims[path]
        if not prim.xformable or not prim.traversable:
            continue
        animated = [attr for attr in prim.attributes.values() if len(attr.times) > 1]
        if animated and prim.instance_proxy:
            raise CookError('instance_pose', paths=(path,), path=path)
        if not base and not animated:
            continue
        samples = [t for attr in animated for t in attr.times]
        if animated:
            a, b = min(samples), max(samples)
            clamped = np.clip(times, a, b)
            unique = tuple(dict.fromkeys(clamped))
            transforms = dict(zip(unique, local_matrices(snapshot, path, unique)))
            local = np.asarray(Vt.Matrix4dArray([transforms[t] for t in clamped])).copy()
            reference = np.asarray(transforms[a] if a in transforms else local_matrix(snapshot, path, a)).copy()
        else:
            reference = np.asarray(local_matrix(snapshot, path, float(times[0]))).copy()
            local = reference[None]
        baked = tuple((attr.name, attr.type_name, tuple(sample_op(snapshot, path, attr.name, times)))
                      for attr in animated) if base else ()
        prims[path] = PrimMotion(local, reference, bool(animated), prim.order if base else (), baked,
                                 prim.attribute_names if base else frozenset(), prim.instance_proxy)
    return XformInput(prims, snapshot.tcps)


def merge_layer(inputs, first, last, fps, *, trim=True):
    """Stack detached local animation and return a transform-only patch."""
    if first > last or fps <= 0:
        raise CookError('output_range')
    frames = np.arange(first, last + 1, dtype=float)
    base = inputs[0]
    authored = {}
    for path, original in base.prims.items():
        motions = [source.prims[path] for source in inputs
                   if path in source.prims and source.prims[path].animated]
        if not motions:
            continue
        validate_matrices(original.local, path)
        if original.instance_proxy:
            raise CookError('instance_pose', paths=(path,), path=path)
        desired = motions[0].local.copy()
        validate_matrices(desired, path)
        for motion in motions[1:]:
            validate_matrices(motion.local, path)
            validate_matrices(motion.reference[None], path)
            # USD row vectors: the left factor acts in the more local space.
            delta = motion.local @ np.linalg.inv(motion.reference)
            delta[np.all(motion.local == motion.reference, axis=(1, 2))] = np.eye(4)
            desired = delta @ desired
        validate_matrices(desired, path)
        correction = desired @ np.linalg.inv(original.local)
        correction[np.all(desired == original.local, axis=(1, 2))] = np.eye(4)
        if trim:
            window_values = []
            for _, _, values in original.baked_ops:
                value = values[0]
                array_type = getattr(Vt, type(value).__name__ + 'Array', None)
                if array_type is not None and type(value).__module__ == 'pxr.Gf':
                    samples = np.asarray(array_type(values), dtype=float).copy()
                    if hasattr(value, 'GetImaginary'):
                        flips = np.sum(samples[1:] * samples[:-1], axis=1) < 0
                        samples[1:] *= np.where(np.cumsum(flips) % 2, -1, 1)[:, None]
                    window_values.append(samples)
                else:
                    window_values.append(values)
            start, end = motion_window(window_values + [correction])
        else:
            start, end = 0, len(frames) - 1
        selected_frames = frames[start:end + 1]
        correction = correction[start:end + 1]
        baked = tuple((name, type_name, values[start:end + 1])
                      for name, type_name, values in original.baked_ops)
        components = decompose_correction(correction)
        suffix = 1
        while True:
            tail = '' if suffix == 1 else f'_{suffix}'
            names = tuple(f'xformOp:{kind}:mmv2FinalPose{tail}' for kind in ('translate', 'orient', 'scale', 'transform'))
            if not any(name in original.attribute_names for name in names):
                break
            suffix += 1
        ops = (tuple(zip(names[:3], (Sdf.ValueTypeNames.Double3, Sdf.ValueTypeNames.Quatd,
                                      Sdf.ValueTypeNames.Double3), components)) if components is not None
               else ((names[3], Sdf.ValueTypeNames.Matrix4d, correction),))
        authored[path] = (ops, (*original.order, *(op[0] for op in ops)), selected_frames, baked)
    patch = Sdf.Layer.CreateAnonymous('mmv2-final-pose.usda')
    patch.timeCodesPerSecond = base.time_codes_per_second
    with Sdf.ChangeBlock():
        for path, (ops, order, selected_frames, baked) in authored.items():
            prim = Sdf.CreatePrimInLayer(patch, path)
            for op_name, type_name, values in baked:
                op = Sdf.AttributeSpec(prim, op_name, type_name)
                for frame, value in zip(selected_frames, values):
                    patch.SetTimeSample(op.path, frame * base.time_codes_per_second / fps, value)
            for name, type_name, values in ops:
                op = Sdf.AttributeSpec(prim, name, type_name)
                for frame, value in zip(selected_frames, values):
                    if type_name == Sdf.ValueTypeNames.Matrix4d:
                        value = Gf.Matrix4d(*value.ravel())
                    elif type_name == Sdf.ValueTypeNames.Double3:
                        value = Gf.Vec3d(*value)
                    patch.SetTimeSample(op.path, frame * base.time_codes_per_second / fps, value)
            attr = Sdf.AttributeSpec(prim, 'xformOpOrder', Sdf.ValueTypeNames.TokenArray,
                                     Sdf.VariabilityUniform)
            attr.default = Vt.TokenArray(order)
    return patch
