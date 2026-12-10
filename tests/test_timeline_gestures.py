import unittest
from dataclasses import replace

from motion_mixer_v2 import timeline_gestures as g


class GestureTest(unittest.TestCase):
    def setUp(self):
        self.row = ('node', '/row', 0)
        self.key = (self.row, 0)
        self.bar = g.Bar(self.key, 10, 10, 2, 2)
        self.layout = g.Layout((
            g.Entry('row', g.Rect(0, 40, 400, 34), 'node', self.row,
                    bars=(self.bar,), has_layers=True),
            g.Entry('layer', g.Rect(24, 74, 376, 34), 'node', self.row,
                    'layer', 'transform', keys=(10, 15, 20)),
        ), 100, 400, 0, 5)
        self.context = g.Context(self.layout, 10, rows=((self.row, ((10, 10, 2, 2), (25, 5, 0, 0))),),
                                 selected=frozenset((self.key,)), view=(0, 60))

    def event(self, kind, position, button='', buttons=(), modifiers=()):
        return g.Event(kind, position, button, frozenset(buttons), frozenset(modifiers))

    def step(self, state, kind, position, button='', buttons=(), modifiers=(), context=None):
        return g.transition(state, self.event(kind, position, button, buttons, modifiers), context or self.context)

    def test_hit_segment_and_parts(self):
        self.assertEqual(g.hit_test(self.layout, (150, 63)).part, 'left')
        hit = g.hit_test(self.layout, (175, 65))
        self.assertEqual((hit.kind, hit.row, hit.segment, hit.part), ('bar', self.row, 0, 'body'))
        self.assertEqual(g.hit_test(self.layout, (150, 91)).key, ('layer', 10))
        self.assertEqual(g.hit_test(self.layout, (20, 50)).kind, 'row_fold')

    def test_warning_hit_has_no_row_identity(self):
        layout = replace(self.layout, entries=(g.Entry('warning', g.Rect(0, 40, 400, 34),
                                                       'node', 'warning text'),))
        hit = g.hit_test(layout, (200, 50))
        self.assertEqual((hit.kind, hit.section, hit.row), ('warning', 'node', None))

    def test_bar_preview_commit_and_neighbor_collision(self):
        state, commands = self.step(g.Idle(), 'press', (175, 65), 'left')
        self.assertEqual(commands[0].kind, 'select_bar')
        state, commands = self.step(state, 'move', (225, 65), buttons=('left',))
        self.assertEqual(commands[0].args[0][self.key][0], 15)
        state, commands = self.step(state, 'release', (225, 65), 'left')
        self.assertIsInstance(state, g.Idle)
        self.assertEqual(commands[0].kind, 'commit_timing')

    def test_bar_click_waits_for_drag_threshold(self):
        state, _ = self.step(g.Idle(), 'press', (175, 65), 'left')
        self.assertIsInstance(state, g.Pending)
        state, commands = self.step(state, 'move', (180, 65), buttons=('left',))
        self.assertIsInstance(state, g.Pending)
        self.assertFalse(commands)
        state, commands = self.step(state, 'release', (180, 65), 'left')
        self.assertEqual([command.kind for command in commands], ['click_bar'])
        state, _ = self.step(g.Idle(), 'press', (175, 65), 'left')
        state, commands = self.step(state, 'move', (185, 65), buttons=('left',))
        self.assertIsInstance(state, g.Bars)
        self.assertEqual(commands[0].kind, 'preview_timing')

    def test_shift_middle_opposite_pivot(self):
        state, _ = self.step(g.Idle(), 'press', (155, 65), 'middle', modifiers=('shift',))
        self.assertEqual(state.part, 'left')
        state, commands = self.step(state, 'move', (145, 65), buttons=('middle',))
        self.assertEqual(commands[0].args[0][self.key][:2], (8, 12))

    def test_right_click_menu_and_drag_zoom(self):
        state, _ = self.step(g.Idle(), 'press', (200, 65), 'right')
        _, commands = self.step(state, 'release', (200, 65), 'right')
        self.assertEqual(commands[0].kind, 'menu')
        state, _ = self.step(g.Idle(), 'press', (200, 65), 'right')
        state, commands = self.step(state, 'move', (225, 65), buttons=('right',))
        self.assertEqual(commands[0].kind, 'zoom')
        _, commands = self.step(state, 'release', (225, 65), 'right')
        self.assertFalse(commands)
        _, commands = g.transition(g.Idle(), g.Event('wheel', (200, 65),
                                   modifiers=frozenset(('ctrl',)), delta=120), self.context)
        self.assertEqual(commands, (g.Command('zoom', (200, 1.2, self.context.view)),))
        _, commands = self.step(g.Idle(), 'home', (0, 0))
        self.assertEqual(commands, (g.Command('fit'),))

    def test_layer_click_alt_and_lost_release(self):
        state, _ = self.step(g.Idle(), 'press', (220, 91), 'left')
        _, commands = self.step(state, 'release', (220, 91), 'left')
        self.assertEqual(commands[-1], g.Command('activate_layer', ('layer',)))
        state, _ = self.step(g.Idle(), 'press', (220, 91), 'left', modifiers=('alt',))
        _, commands = self.step(state, 'release', (220, 91), 'left')
        self.assertEqual([c.kind for c in commands], ['add_key', 'activate_layer'])
        state, _ = self.step(g.Idle(), 'press', (150, 91), 'left')
        state, commands = self.step(state, 'press', (150, 91), 'left')
        self.assertEqual(commands[0].kind, 'activate_layer')
        self.assertIsInstance(state, g.Idle)
        self.assertEqual(commands[-1].kind, 'retry_press')
        state, _ = g.transition(state, commands[-1].args[0], self.context)
        self.assertIsInstance(state, g.Keys)

    def test_band_threshold_and_key_collision(self):
        state, _ = self.step(g.Idle(), 'press', (210, 91), 'left')
        state, commands = self.step(state, 'move', (205, 91), buttons=('left',))
        self.assertIsInstance(state, g.Pending)
        self.assertFalse(commands)
        state, commands = self.step(state, 'move', (145, 91), buttons=('left',))
        self.assertIsInstance(state, g.Band)
        self.assertEqual(commands[0].args[0], frozenset((('layer', 10), ('layer', 15), ('layer', 20))))
        ctx = replace(self.context, forbidden=frozenset((1, 2)))
        state, _ = self.step(g.Idle(), 'press', (150, 91), 'left', context=ctx)
        state, commands = self.step(state, 'move', (160, 91), buttons=('left',), context=ctx)
        self.assertEqual(commands[0].args[1], 0)

    def test_key_motion_below_threshold_does_not_move(self):
        state, _ = self.step(g.Idle(), 'press', (150, 91), 'left')
        state, _ = self.step(state, 'move', (159, 91), buttons=('left',))
        _, commands = self.step(state, 'release', (159, 91), 'left')
        self.assertNotIn('commit_keys', [command.kind for command in commands])

    def test_ctrl_escape_scrub_and_refresh(self):
        _, commands = self.step(g.Idle(), 'press', (150, 91), 'left', modifiers=('ctrl',))
        self.assertEqual(commands[0].kind, 'toggle_key')
        _, commands = self.step(g.Idle(), 'press', (175, 65), 'left', modifiers=('ctrl',))
        self.assertEqual(commands[0].kind, 'toggle_bar')
        state, commands = self.step(g.Idle(), 'press', (150, 10), 'left')
        self.assertEqual(commands[0], g.Command('queue_frame', (10,)))
        state, commands = self.step(state, 'release', (160, 10), 'left')
        self.assertEqual(commands[0], g.Command('flush_frame', (12,)))
        state, _ = self.step(g.Idle(), 'press', (175, 65), 'left')
        state, commands = self.step(state, 'refresh', (0, 0))
        self.assertEqual(commands[0].kind, 'rebind_timing')
        state, commands = self.step(state, 'refresh', (0, 0), context=replace(self.context, rows=()))
        self.assertIsInstance(state, g.Idle)
        self.assertEqual(commands[0].kind, 'restore')
        _, commands = self.step(g.Idle(), 'escape', (0, 0))
        self.assertEqual(commands[0].kind, 'clear_selection')

    def test_multi_bar_scale_and_refresh_retains_preview(self):
        second = ('node', '/second', 0)
        second_key = (second, 0)
        ctx = replace(self.context, rows=self.context.rows + ((second, ((30, 10, 2, 2),)),),
                      bars=frozenset((self.key, second_key)), selected=frozenset((self.key, second_key)))
        state, _ = self.step(g.Idle(), 'press', (175, 65), 'middle', modifiers=('shift',), context=ctx)
        self.assertEqual(state.pivot, 40)
        state, commands = self.step(state, 'move', (165, 65), buttons=('middle',), context=ctx)
        values = commands[0].args[0]
        self.assertEqual(values[self.key][:2], (8, 11))
        self.assertEqual(values[second_key][:2], (29, 11))
        retained, _ = self.step(state, 'refresh', (0, 0), context=ctx)
        self.assertEqual(retained.values, state.values)
        _, commands = self.step(retained, 'release', (165, 65), 'middle', context=ctx)
        self.assertEqual(commands[0].args[1], values)

    def test_scrub_continuous_cancel_and_escape_restore(self):
        state, _ = self.step(g.Idle(), 'press', (150, 10), 'left')
        state, first = self.step(state, 'move', (155, 10), buttons=('left',))
        state, second = self.step(state, 'move', (165, 10), buttons=('left',))
        self.assertEqual((first[0].args[0], second[0].args[0]), (11, 13))
        state, commands = self.step(state, 'cancel', (0, 0))
        self.assertEqual(commands, (g.Command('restore', (self.context,)),))
        state, _ = self.step(g.Idle(), 'press', (175, 65), 'left')
        state, _ = self.step(state, 'move', (185, 65), buttons=('left',))
        state, commands = self.step(state, 'escape', (0, 0))
        self.assertIsInstance(state, g.Idle)
        self.assertEqual([c.kind for c in commands], ['restore'])
        self.assertEqual(commands[0].args[0], self.context)

    def test_single_ease_preview(self):
        state, _ = self.step(g.Idle(), 'press', (160, 52), 'left')
        self.assertEqual(state.part, 'easein')
        state, commands = self.step(state, 'move', (170, 52), buttons=('left',))
        self.assertEqual(commands[0].args[0][self.key], (10, 10, 4, 2))
        _, commands = self.step(state, 'release', (170, 52), 'left')
        self.assertEqual(commands[0].args[1][self.key], (10, 10, 4, 2))

    def test_cursor_for_hover_and_active_drags(self):
        cases = (
            ((100, 60), 'split_h'),
            ((150, 10), 'size_h'),
            ((150, 63), 'size_h'),
            ((200, 63), 'size_h'),
            ((160, 52), 'point'),
            ((175, 65), 'open_hand'),
            ((20, 50), 'point'),
            ((150, 91), 'point'),
            ((40, 91), 'point'),
            ((350, 65), 'arrow'),
        )
        for point, expected in cases:
            with self.subTest(point=point):
                self.assertEqual(g.cursor_for(g.Idle(), self.layout, point), expected)
        drag_body, _ = self.step(g.Idle(), 'press', (175, 65), 'left')
        self.assertEqual(g.cursor_for(drag_body, self.layout, (350, 65)), 'closed_hand')
        drag_edge, _ = self.step(g.Idle(), 'press', (150, 63), 'left')
        self.assertEqual(g.cursor_for(drag_edge, self.layout, (350, 65)), 'size_h')
        drag_split = g.Splitter('left', (100, 60), self.context)
        self.assertEqual(g.cursor_for(drag_split, self.layout, (250, 60)), 'split_h')

    def test_blank_drag_marquee_selects_bars_and_click_clears(self):
        # Single click on blank timeline clears selection without starting a band.
        state, commands = self.step(g.Idle(), 'press', (320, 60), 'left')
        self.assertIsInstance(state, g.Pending)
        self.assertEqual([c.kind for c in commands], ['clear_selection'])
        state, commands = self.step(state, 'release', (320, 60), 'left')
        self.assertIsInstance(state, g.Idle)
        self.assertEqual(commands, ())
        # Drag across the bar marquee-selects it and syncs viewport on release.
        state, _ = self.step(g.Idle(), 'press', (140, 42), 'left')
        state, commands = self.step(state, 'move', (210, 70), buttons=('left',))
        self.assertIsInstance(state, g.Band)
        self.assertEqual(state.kind, 'bars')
        self.assertEqual(commands, (g.Command('select_bars', (frozenset((self.key,)), False)),))
        state, commands = self.step(state, 'release', (210, 70), 'left')
        self.assertIsInstance(state, g.Idle)
        self.assertEqual(commands, (g.Command('select_bars', (frozenset((self.key,)), True)),))

    def test_snapping_to_targets_and_1x_duration_with_alt_override(self):
        ctx = replace(self.context, snap_enabled=True, snap_targets=(15.0, 28.0),
                      action_spans=((self.row, 14.0),))
        # Drag body near target 15 (10 + 4.4 -> snaps to 15, delta=5).
        state, _ = self.step(g.Idle(), 'press', (175, 65), 'left', context=ctx)
        state, commands = self.step(state, 'move', (197, 65), buttons=('left',), context=ctx)
        self.assertEqual(state.snap_frame, 15.0)
        self.assertEqual(commands[0].args[0][self.key][0], 15)
        # Holding Alt disables snapping.
        state_alt, commands_alt = self.step(state, 'move', (197, 65), buttons=('left',), modifiers=('alt',), context=ctx)
        self.assertIsNone(state_alt.snap_frame)
        self.assertEqual(commands_alt[0].args[0][self.key][0], 14)
        # Stretch right edge near 1.0x duration (start=10 + span=14 -> end=24).
        state_r, _ = self.step(g.Idle(), 'press', (200, 63), 'left', context=ctx)
        state_r, commands_r = self.step(state_r, 'move', (218, 63), buttons=('left',), context=ctx)
        self.assertEqual(state_r.snap_frame, 24.0)
        self.assertEqual(commands_r[0].args[0][self.key][1], 14)

    def test_collapsed_group_summary_bar_drags_descendants_and_shift_wheel_pans(self):
        group_entry = g.Entry('group', g.Rect(0, 40, 400, 34), 'node', 'grp',
                              summary=(10.0, 30.0), group_bars=(self.key,))
        layout = replace(self.layout, entries=(group_entry,))
        ctx = replace(self.context, layout=layout)
        self.assertEqual(g.cursor_for(g.Idle(), layout, (175, 55)), 'open_hand')
        state, _ = self.step(g.Idle(), 'press', (175, 55), 'left', context=ctx)
        state, commands = self.step(state, 'move', (200, 55), buttons=('left',), context=ctx)
        self.assertIsInstance(state, g.Bars)
        self.assertEqual(commands[0].args[0][self.key][0], 15)
        _, pan_cmds = g.transition(g.Idle(), g.Event('wheel', (200, 55),
                                   modifiers=frozenset(('shift',)), delta=120), ctx)
        self.assertEqual(pan_cmds[0].kind, 'pan_wheel')


if __name__ == '__main__':
    unittest.main()
