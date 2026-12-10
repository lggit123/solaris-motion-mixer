import ast
from pathlib import Path
import unittest


class MotionReadBoundaryTest(unittest.TestCase):
    def test_usd_xform_reads_stay_in_motion(self):
        root = Path(__file__).resolve().parents[1] / 'src' / 'motion_mixer_v2'
        forbidden = {'GetTimeSamples', 'GetNumTimeSamples', 'GetLocalTransformation',
                     'GetOrderedXformOps', 'TraverseAll', 'Traverse', 'Get'}
        violations = []
        for name in ('retime.py', 'final_pose.py', 'lop.py', 'timeline_model.py', 'layer_cache.py'):
            tree = ast.parse((root / name).read_text())
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in forbidden):
                    violations.append(f'{name}:{node.lineno}: {node.func.attr}')
        self.assertEqual(violations, [])
