from pathlib import Path
from tempfile import TemporaryDirectory
import logging
import shutil

import hou

from .strings import tr
from .timeline_model import selected_paths


_localized_shelf = TemporaryDirectory(prefix='mmv2-shelf-')


def create_correction(lop_node=None, paths=None):
    if lop_node is None:
        lop_node = next((n for n in hou.selectedNodes() if isinstance(n, hou.LopNode)), None)
        if lop_node is None:
            network = hou.node('/stage')
            if hou.isUIAvailable():
                viewer = hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
                if viewer is not None and isinstance(viewer.pwd(), hou.LopNetwork):
                    network = viewer.pwd()
            lop_node = network.displayNode()
    if not isinstance(lop_node, hou.LopNode):
        raise ValueError(tr('no_correction_lop'))
    paths = tuple(selected_paths(lop_node) if paths is None else paths)
    if not paths:
        raise ValueError(tr('no_selection'))
    with hou.undos.group(tr('create_correction')):
        node = lop_node.parent().createNode('xform', 'correction')
        node.setInput(0, lop_node)
        node.parm('primpattern').set(' '.join(paths))
        node.parm('xformdescription').set(node.name())
        node.parm('usexformcommonapi').set(False)
    return node


def localize_shelf():
    try:
        source = Path(__file__).resolve().parents[2] / 'houdini/toolbar/motion_mixer_v2.shelf'
        destination = Path(_localized_shelf.name) / source.name
        shutil.copyfile(source, destination)
        hou.shelves.loadFile(str(destination))
        hou.shelves.tool('mmv2_create_correction').setLabel(tr('create_correction'))
    except Exception as error:
        logging.getLogger(__name__).warning('Motion Mixer v2 shelf localization failed: %s', error)
