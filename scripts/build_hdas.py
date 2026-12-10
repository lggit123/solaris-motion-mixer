from pathlib import Path
import hou
from motion_mixer_v2.strings import STRINGS

ROOT = Path(__file__).resolve().parents[1]
LOCALIZED = ROOT / 'houdini/localized/zh/motion_mixer_v2.hda'


def build_retime():
    network = hou.node('/stage') or hou.node('/').createNode('lopnet', 'stage')
    node = network.createNode('subnet', 'mmv2_build')
    from motion_mixer_v2.rows import parm_templates
    fields = parm_templates()
    group = hou.ParmTemplateGroup()
    mode = hou.MenuParmTemplate('outputrangemode', 'Output range source',
        menu_items=('input', 'manual'), menu_labels=('From input stage', 'Manual'))
    mode.hide(True)
    group.append(mode)
    output_range = hou.IntParmTemplate('outputrange', 'Output frame range', 2,
        default_value=(1, 240))
    output_range.setDisableWhen('{ outputrangemode == 0 }')
    output_range.hide(True)
    group.append(output_range)
    rows = hou.FolderParmTemplate('rows', 'Rows', parm_templates=fields,
                                 folder_type=hou.folderType.MultiparmBlock)
    rows.setDefaultValue(0)
    rows.setScriptCallback('from motion_mixer_v2.timeline_model import rows_changed; rows_changed(kwargs)')
    rows.setScriptCallbackLanguage(hou.scriptLanguage.Python)
    group.append(rows)
    curves = hou.FolderParmTemplate('curves', 'Time curves',
        folder_type=hou.folderType.MultiparmBlock, parm_templates=(
            hou.StringParmTemplate('curveid#', 'ID', 1, is_hidden=True),
            hou.StringParmTemplate('curvename#', 'Name', 1),
            hou.StringParmTemplate('curvepattern#', 'Primitive pattern', 1),
            hou.ToggleParmTemplate('curvebypass#', 'Bypass'),
            hou.FloatParmTemplate('mmv2frame#', 'Read frame', 1)))
    curves.hide(True)
    group.append(curves)
    collapsed = hou.ToggleParmTemplate('mmv2_collapsed', 'Collapsed')
    collapsed.hide(True)
    collapsed.setTags({'cook_dependent': '0'})
    group.append(collapsed)
    group.append(hou.StringParmTemplate('mmv2_layer_warning', 'Layer warning', 1, is_hidden=True))
    node.setParmTemplateGroup(group)
    child = node.createNode('pythonscript', 'retime')
    child.setInput(0, node.indirectInputs()[0])
    child.parm('python').set('from motion_mixer_v2.lop import cook_retime\ncook_retime(hou.pwd())')
    editable = node.createNode('subnet', 'layers')
    editable.setInput(0, child)
    layer_break = editable.createNode('layerbreak', 'layer_break')
    layer_break.setInput(0, editable.indirectInputs()[0])
    layer_tail = editable.createNode('null', 'layer_tail')
    layer_tail.setInput(0, layer_break)
    editable.node('output0').setInput(0, editable.indirectInputs()[0])
    layer_cache = node.createNode('pythonscript', 'layer_cache')
    layer_cache.setInput(0, editable)
    layer_cache.parm('python').set('from motion_mixer_v2.layer_cache import cook\ncook(hou.pwd())')
    warning = node.createNode('error', 'layers_warning')
    warning.parm('numerror').set(1)
    warning.parm('severity1').set('warn')
    warning.parm('enable1').set(True)
    warning.parm('errormsg1').setExpression('chs("../mmv2_layer_warning")')
    warning.setInput(0, layer_cache)
    node.node('output0').setInput(0, warning)
    warning.setDisplayFlag(True)
    hda_path = str(ROOT / 'houdini/otls/motion_mixer_v2.hda')
    asset = node.createDigitalAsset(name='mm_layer',
        hda_file_name=hda_path,
        description='mm_layer', min_num_inputs=1, max_num_inputs=1, create_backup=False)
    definition = asset.type().definition()
    definition.addSection('EditableNodes', 'layers')
    definition.addSection('MessageNodes', 'retime layers_warning')
    for event in ('OnCreated', 'OnLoaded'):
        definition.addSection(event, 'from motion_mixer_v2.migrations import migrate, mark_created\n'
                                     + ('mark_created(kwargs["node"])\n' if event == 'OnCreated' else 'migrate(kwargs["node"])\n')
                                     + 'from motion_mixer_v2.timeline_model import watch_rows\n'
                                     'from motion_mixer_v2.layers import watch\n'
                                     'watch_rows(kwargs["node"])\n'
                                     'watch(kwargs["node"])\n')
        definition.setExtraFileOption(event + '/IsPython', True)
    save_definition(asset, group)
    LOCALIZED.parent.mkdir(parents=True, exist_ok=True)
    definition.copyToHDAFile(str(LOCALIZED))
    # Keep legacy type name hidden via OPcustomize so saved HIPs load seamlessly.
    definition.copyToHDAFile(hda_path, new_name='mmv2_motion_retime', new_menu_name='mm_layer (legacy)')
    definition.copyToHDAFile(str(LOCALIZED), new_name='mmv2_motion_retime', new_menu_name='mm_layer (legacy)')


def save_definition(asset, group):
    definition = asset.type().definition()
    options = definition.options()
    options.setSaveInitialParmsAndContents(True)
    options.setSaveSpareParms(True)
    definition.setParmTemplateGroup(group, create_backup=False)
    definition.setOptions(options)
    definition.save(definition.libraryFilePath(), template_node=asset, options=options, create_backup=False)
    print('BUILT', asset.type().name())
    asset.destroy()


def build_merge():
    network = hou.node('/stage')
    node = network.createNode('subnet', 'mmv2_merge_build')
    group = hou.ParmTemplateGroup()
    mode = hou.MenuParmTemplate('outputrangemode', 'Output range source',
        menu_items=('input', 'manual'), menu_labels=('From input stage', 'Manual'))
    mode.hide(True)
    group.append(mode)
    output_range = hou.IntParmTemplate('outputrange', 'Output frame range', 2,
        default_value=(1, 240))
    output_range.setDisableWhen('{ outputrangemode == 0 }')
    output_range.hide(True)
    group.append(output_range)
    node.setParmTemplateGroup(group)
    fetch = node.createNode('fetch', 'base_input')
    fetch.parm('loppath').setExpression("hou.pwd().parent().input(0).path() if hou.pwd().parent().input(0) else ''", hou.exprLanguage.Python)
    child = node.createNode('pythonscript', 'merge')
    child.setInput(0, fetch)
    child.parm('python').set('from motion_mixer_v2.lop import cook_merge\ncook_merge(hou.pwd())')
    node.node('output0').setInput(0, child)
    child.setDisplayFlag(True)
    hda_path = str(ROOT / 'houdini/otls/motion_mixer_v2.hda')
    asset = node.createDigitalAsset(name='mm_stage',
        hda_file_name=hda_path,
        description='mm_stage', min_num_inputs=2, max_num_inputs=999, create_backup=False)
    definition = asset.type().definition()
    for event in ('OnCreated', 'OnLoaded'):
        definition.addSection(event, 'from motion_mixer_v2.migrations import migrate, mark_created\n'
                                     + ('mark_created(kwargs["node"])\n' if event == 'OnCreated' else 'migrate(kwargs["node"])\n')
                                     + 'from motion_mixer_v2.lop import localize_merge\n'
                                     'localize_merge(kwargs["node"])\n')
        definition.setExtraFileOption(event + '/IsPython', True)
    save_definition(asset, group)
    definition.copyToHDAFile(str(LOCALIZED))
    definition.copyToHDAFile(hda_path, new_name='mm_stage_merge', new_menu_name='mm_stage (legacy)')
    definition.copyToHDAFile(str(LOCALIZED), new_name='mm_stage_merge', new_menu_name='mm_stage (legacy)')
    for name, key in (('outputrange', 'output_range_label'), ('outputrangemode', 'output_range_source')):
        template = group.find(name)
        template.setLabel(STRINGS[key]['zh'])
        if name == 'outputrangemode':
            template.setMenuLabels(('来自输入舞台', '手动'))
        group.replace(name, template)
    for item in hou.hda.definitionsInFile(str(LOCALIZED)):
        if item.nodeTypeName() in ('mm_stage', 'mm_stage_merge'):
            item.setParmTemplateGroup(group, create_backup=False)


if __name__ == '__main__':
    hou.hscript('otconfig -b 0')
    for directory in ('otls', 'localized/zh'):
        library = ROOT / 'houdini' / directory / 'motion_mixer_v2.hda'
        if str(library) in hou.hda.loadedFiles():
            hou.hda.uninstallFile(str(library), change_oplibraries_file=False)
        if library.exists():
            library.unlink()
    build_retime()
    build_merge()
