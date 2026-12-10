"""The Motion Retime multiparm schema and its read/write boundary."""
from dataclasses import dataclass

from .retime import Row, Segment
from .strings import tr

SPEED_EXPRESSION = "__import__('motion_mixer_v2.lop', fromlist=['speed']).speed(hou.pwd(), hou.evaluatingParm().multiParmInstanceIndices()[0])"
LAYER_TYPES = ('mm_layer', 'mmv2_motion_retime')
STAGE_TYPES = ('mm_stage', 'mm_stage_merge')


@dataclass(frozen=True)
class Field:
    name: str
    attr: str
    kind: str
    label: str
    default: object = 0.0
    disable: str = ''


ROW_FIELDS = (
    Field('target', 'target', 'string', 'Target', ''),
    Field('start', 'start', 'float', 'Start frame', 1, '{ segments# > 0 }'),
    Field('duration', 'duration', 'float', 'Duration', 0, '{ segments# > 0 }'),
    Field('speed', 'speed', 'speed', 'Speed', 0, '{ rows >= 0 }'),
    Field('easein', 'ease_in', 'float', 'Ease in', 0, '{ segments# > 0 }'),
    Field('easeout', 'ease_out', 'float', 'Ease out', 0, '{ segments# > 0 }'),
    Field('reverse', 'reverse', 'toggle', 'Reverse', False),
    Field('prehold', 'pre_hold', 'toggle', 'Hold before', True),
    Field('posthold', 'post_hold', 'toggle', 'Hold after', True),
    Field('stagger', 'stagger', 'float', 'Stagger step', 0),
    Field('segments', 'segments', 'multiparm', 'Segments', 0),
)
SEGMENT_FIELDS = (
    Field('segstart', 'start', 'float', 'Start frame'),
    Field('segduration', 'duration', 'float', 'Duration'),
    Field('segu0', 'u0', 'float', 'Source start'),
    Field('segu1', 'u1', 'float', 'Source end'),
    Field('segeasein', 'ease_in', 'float', 'Ease in'),
    Field('segeaseout', 'ease_out', 'float', 'Ease out'),
)


def parm_name(field, index, segment=None):
    suffix = str(index) if segment is None else f'{index}_{segment + 1}'
    return f'{field}{suffix}'


def read_field(node, index, field):
    return node.evalParm(parm_name(field, index))


def read_row(node, index):
    if not isinstance(index, int) or not 1 <= index <= node.evalParm('rows'):
        raise ValueError(tr('row_range', index=index))
    values = {field.attr: node.evalParm(parm_name(field.name, index))
              for field in ROW_FIELDS if field.kind not in ('speed', 'multiparm')}
    count = read_field(node, index, 'segments')
    segments = tuple(Segment(*(node.evalParm(parm_name(field.name, index, i))
                               for field in SEGMENT_FIELDS)) for i in range(count))
    return Row(paths=(), index=index, segments=segments, _validate=False, **values)


def read_rows(node):
    return tuple(read_row(node, i) for i in range(1, node.evalParm('rows') + 1))


def write_row(node, index, **fields):
    names = {field.attr: field.name for field in ROW_FIELDS if field.kind != 'speed'}
    node.setParms({parm_name(names[name], index): value for name, value in fields.items()})


def write_segment(node, index, segment, **fields):
    names = {field.attr: field.name for field in SEGMENT_FIELDS}
    node.setParms({parm_name(names[name], index, segment): value for name, value in fields.items()})


def parm_templates():
    import hou
    fields = []
    for field in ROW_FIELDS:
        name = field.name + '#'
        if field.kind == 'string':
            template = hou.StringParmTemplate(name, field.label, 1, default_value=(field.default,))
            if field.name == 'target':
                template.setScriptCallback(
                    'from motion_mixer_v2.timeline_model import target_changed; target_changed(kwargs)')
                template.setScriptCallbackLanguage(hou.scriptLanguage.Python)
        elif field.kind == 'toggle':
            template = hou.ToggleParmTemplate(name, field.label, default_value=field.default)
        elif field.kind == 'speed':
            template = hou.FloatParmTemplate(name, field.label, 1, default_expression=(SPEED_EXPRESSION,),
                default_expression_language=(hou.scriptLanguage.Python,))
        elif field.kind == 'multiparm':
            segments = [hou.FloatParmTemplate(item.name + '#_#', item.label, 1,
                                               default_value=(item.default,), is_hidden=True)
                        for item in SEGMENT_FIELDS]
            template = hou.FolderParmTemplate(name, field.label, parm_templates=segments,
                                               folder_type=hou.folderType.MultiparmBlock)
        else:
            template = hou.FloatParmTemplate(name, field.label, 1, default_value=(field.default,))
        if field.disable:
            template.setDisableWhen(field.disable)
        if field.name != 'target':
            template.hide(True)
        fields.append(template)
    return fields
