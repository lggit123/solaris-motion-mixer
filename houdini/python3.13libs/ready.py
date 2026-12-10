import logging

try:
    import hou
    if hou.isUIAvailable():
        import hdefereval
        from motion_mixer_v2.correction import localize_shelf
        hdefereval.executeDeferredAfterWaiting(localize_shelf, 1)
except Exception as error:
    logging.getLogger('motion_mixer_v2.correction').warning(
        'Motion Mixer v2 shelf startup failed: %s', error)
