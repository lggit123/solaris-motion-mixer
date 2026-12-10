import unittest
from motion_mixer_v2.retime import Row, progress


class MappingTest(unittest.TestCase):
    def test_ease_endpoints_and_speed(self):
        row = Row(('/P',), 49, 30, 5, 5)
        self.assertEqual(progress(49, row), 0)
        self.assertEqual(progress(79, row), 1)
        self.assertLess(progress(49.0001, row) / .0001, .00001)
        self.assertLess((1 - progress(78.9999, row)) / .0001, .00001)
        self.assertAlmostEqual(progress(65, row) - progress(64, row), 1 / 25)

    def test_reverse_hold_and_stagger(self):
        row = Row(('/A', '/B'), 49, 24, reverse=True, stagger=3)
        self.assertEqual(progress(-20, row), 1)
        self.assertEqual(progress(100, row), 0)
        self.assertEqual(progress(52, row, 1), 1)
        self.assertEqual(progress(76, row, 1), 0)
        self.assertEqual(progress(61, row), progress(64, row, 1))

    def test_full_ease_and_multiturn(self):
        row = Row(('/P',), 0, 24, 12, 12)
        self.assertEqual(progress(12, row), .5)
        turns = [1080 * progress(f, row) for f in range(25)]
        self.assertEqual(turns[-1] - turns[0], 1080)
        self.assertTrue(all(a <= b for a, b in zip(turns, turns[1:])))

    def test_invalid_clock(self):
        for args in ((0, 0, 0, 0), (0, 24, 20, 10), (0, 24, -1, 0)):
            with self.assertRaises(ValueError):
                Row(('/P',), *args)


if __name__ == '__main__':
    unittest.main()
