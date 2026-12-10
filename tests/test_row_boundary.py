import ast
from pathlib import Path
import unittest


class RowBoundaryTest(unittest.TestCase):
    def test_multiparm_names_are_formatted_only_by_codec(self):
        root = Path(__file__).resolve().parents[1] / 'src' / 'motion_mixer_v2'
        names = {'target', 'start', 'duration', 'speed', 'easein', 'easeout', 'reverse',
                 'prehold', 'posthold', 'stagger', 'segments', 'segstart', 'segduration',
                 'segu0', 'segu1', 'segeasein', 'segeaseout'}
        violations = []
        for path in root.glob('*.py'):
            if path.name == 'rows.py':
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if not isinstance(node, ast.JoinedStr) or len(node.values) < 2:
                    continue
                first = node.values[0]
                if (isinstance(first, ast.Constant) and first.value in names
                        or isinstance(first, ast.FormattedValue) and isinstance(first.value, ast.Name)
                        and first.value.id == 'name' and isinstance(node.values[1], ast.FormattedValue)):
                    violations.append(f'{path.name}:{node.lineno}')
        self.assertEqual(violations, [])


class RowCodecTest(unittest.TestCase):
    def test_read_and_atomic_writes(self):
        from motion_mixer_v2 import rows

        class Node:
            def __init__(self):
                self.values = {'rows': 1, 'target1': '/A', 'start1': 3, 'duration1': 10,
                               'easein1': 2, 'easeout1': 1, 'reverse1': 0, 'prehold1': 0,
                               'posthold1': 1, 'stagger1': 4, 'segments1': 0}
                self.writes = []

            def evalParm(self, name):
                return self.values[name]

            def setParms(self, values):
                self.writes.append(values)
                self.values.update(values)

        node = Node()
        row, = rows.read_rows(node)
        self.assertEqual((row.target, row.ease_in, row.pre_hold, row.post_hold), ('/A', 2, 0, 1))
        rows.write_row(node, 1, start=5, ease_in=3)
        rows.write_segment(node, 1, 0, start=5, duration=6)
        self.assertEqual(node.writes, [{'start1': 5, 'easein1': 3},
                                       {'segstart1_1': 5, 'segduration1_1': 6}])
