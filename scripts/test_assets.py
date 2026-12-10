"""Optional external-asset helper for public tests (skips gracefully when absent)."""
import os
from pathlib import Path
import unittest


def asset_path(name: str) -> Path:
    root = os.environ.get('MMV2_ASSETS')
    if not root:
        raise unittest.SkipTest('Optional external assets not configured (set MMV2_ASSETS)')
    path = Path(root) / name
    if not path.exists():
        raise unittest.SkipTest(f'Optional external asset not found: {name}')
    return path


def require_assets(*names: str):
    return tuple(asset_path(name) for name in names)
