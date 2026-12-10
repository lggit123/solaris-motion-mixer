import unittest
from motion_mixer_v2 import timeline_model as model


class BatchTimingTest(unittest.TestCase):
    def test_single_bar_keeps_legacy_rounding_and_ease(self):
        rows = {'a': ((-1.5, 1, 0, 0), (0, 2, 1, 0))}
        self.assertEqual(model.batch_timing(rows, {('a', 1)}, 'left', -6)['a', 1],
                         (-0.5, 2.5, 1, 0))
        rows = {'a': ((0.5, 1, 0, 0),)}
        self.assertEqual(model.batch_timing(rows, {('a', 0)}, 'body', -6)['a', 0],
                         (-6, 1, 0, 0))
        self.assertEqual(model.batch_timing(rows, {('a', 0)}, 'easein', 1)['a', 0],
                         (0, 1, 1, 0))
        self.assertEqual(model.batch_timing(rows, {('a', 0)}, 'right', 0)['a', 0],
                         (0.5, 1, 0, 0))

    def test_single_bar_rounding_cannot_cross_fractional_neighbours(self):
        rows = {'a': ((-0.5, 1, 0, 0), (0.5, 2, 0, 0), (2.5, 1, 0, 0))}
        right = model.batch_timing(rows, {('a', 1)}, 'right', 1)['a', 1]
        self.assertGreaterEqual(right[0], 0.5)
        self.assertLessEqual(right[0] + right[1], 2.5)
        rows = {'a': ((-0.5, 1, 0, 0), (0.5, 0.5, 0, 0), (1, 1, 0, 0))}
        self.assertEqual(model.batch_timing(rows, {('a', 1)}, 'body', 1)['a', 1],
                         rows['a'][1])

    def test_move_clamps_to_unselected_neighbour_and_keeps_offsets(self):
        rows = {'a': ((0, 5, 1, 1), (8, 5, 0, 0)), 'b': ((2, 5, 0, 0),)}
        result = model.batch_timing(rows, {('a', 0), ('b', 0)}, 'body', 10)
        self.assertEqual(result['a', 0][0], 3)
        self.assertEqual(result['b', 0][0], 5)

    def test_stagger_respects_segment_neighbours(self):
        rows = {'a': ((0, 5, 1, 1), (8, 5, 0, 0)), 'b': ((0, 5, 0, 0),)}
        selected = {('a', 0), ('b', 0)}
        result = model.batch_timing(rows, selected, 'body', {('a', 0): 6, ('b', 0): 12})
        self.assertEqual(result['a', 0][0], 3)
        self.assertEqual(result['b', 0][0], 6)

    def test_scaling_uses_one_pivot_and_collision_limit(self):
        rows = {'a': ((0, 5, 1, 1), (10, 5, 0, 0)), 'b': ((5, 5, 2, 1),)}
        result = model.batch_timing(rows, {('a', 0), ('b', 0)}, 'scale', 20, 0)
        self.assertEqual(result['a', 0], (0, 10, 2, 2))
        self.assertEqual(result['b', 0], (10, 10, 4, 2))

    def test_scale_rounds_boundaries_and_eases_together(self):
        rows = {'a': ((0, 5, 1, 2), (5, 5, 2, 1)), 'b': ((2, 5, 1, 1),)}
        result = model.batch_timing(rows, {('a', 0), ('a', 1), ('b', 0)}, 'scale', 3, 0)
        self.assertEqual(result['a', 0], (0, 6, 1, 2))
        self.assertEqual(result['a', 1], (6, 7, 3, 1))
        self.assertEqual(result['b', 0], (3, 6, 1, 1))

    def test_scale_rounding_respects_fractional_neighbour(self):
        rows = {'a': ((0, 5, 1, 1), (8.6, 2, 0, 0)), 'b': ((0, 5, 1, 1),)}
        result = model.batch_timing(rows, {('a', 0), ('b', 0)}, 'scale', 10, 0)
        self.assertEqual(result['a', 0], (0, 8, 2, 2))
        self.assertLessEqual(result['a', 0][0] + result['a', 0][1], 8.6)

    def test_edge_clamps_for_selected_neighbour_and_minimum_duration(self):
        rows = {'a': ((0, 5, 1, 1), (8, 5, 0, 0)), 'b': ((0, 2, 0, 0),)}
        result = model.batch_timing(rows, {('a', 0), ('a', 1), ('b', 0)}, 'right', 10)
        self.assertEqual(result['a', 0][1], 8)
        self.assertEqual(result['a', 1][1], 8)
        result = model.batch_timing(rows, {('a', 0), ('b', 0)}, 'right', -10)
        self.assertEqual(result['b', 0][1], 1)
        self.assertEqual(result['a', 0][1], 4)

    def test_existing_subframe_duration_is_not_shortened_or_reversed(self):
        rows = {'a': ((0, .5, 0, 0),), 'b': ((2, 2, 0, 0),)}
        result = model.batch_timing(rows, {('a', 0), ('b', 0)}, 'right', -5)
        self.assertEqual(result['a', 0][1], .5)
        self.assertEqual(result['b', 0][1], 2)

    def test_collision_roundoff_does_not_overlap(self):
        start, duration, neighbour = -73.12715117751975, 42.5242531099244, -7.689659498296926
        rows = {'a': ((start, duration, 0, 0), (neighbour, 2, 0, 0)),
                'b': ((start + 1, 4, 0, 0),)}
        result = model.batch_timing(rows, {('a', 0), ('b', 0)}, 'scale', 100, start)
        self.assertLessEqual(result['a', 0][0] + result['a', 0][1], neighbour)
