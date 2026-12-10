#!/usr/bin/env python3
"""Cross-platform Houdini package installer for Solaris Motion Mixer.

Usage:
  python3 install.py                          # Auto-detect Houdini 22.0 user dir
  python3 install.py --lang zh                # Force Chinese UI (or --lang en)
  python3 install.py --houdini-dir ~/houdini22.0
  python3 install.py --uninstall
"""
import argparse
import json
import os
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parent
PACKAGE_NAME = 'solaris_motion_mixer.json'
DEFAULT_VERSION = '22.0'


def detect_houdini_dir(version: str) -> Path:
    env_dir = os.environ.get('HOUDINI_USER_PREF_DIR')
    if env_dir:
        return Path(env_dir.replace('__HVER__', version)).expanduser()
    home = Path.home()
    system = platform.system()
    if system == 'Windows':
        return home / 'Documents' / f'houdini{version}'
    if system == 'Darwin':
        return home / 'Library' / 'Preferences' / 'houdini' / version
    return home / f'houdini{version}'


def build_package(root: Path, lang: str | None) -> dict:
    root_str = root.resolve().as_posix()
    env = [
        {'MOTION_MIXER_V2_ROOT': root_str},
        {'PYTHONPATH': {'value': '$MOTION_MIXER_V2_ROOT/src', 'method': 'append'}},
        {'HOUDINI_PYTHON_PANEL_PATH': {'value': '$MOTION_MIXER_V2_ROOT/python_panels', 'method': 'append'}},
    ]
    if lang:
        env.append({'MOTION_MIXER_V2_LANG': lang})
    return {
        'enable': True,
        'env': env,
        'path': '$MOTION_MIXER_V2_ROOT/houdini',
    }


def main():
    parser = argparse.ArgumentParser(description='Install or uninstall Solaris Motion Mixer Houdini package.')
    parser.add_argument('--houdini-dir', type=Path, default=None,
                        help='Houdini user preference directory (e.g. ~/houdini22.0 or ~/Documents/houdini22.0)')
    parser.add_argument('--version', default=DEFAULT_VERSION,
                        help=f'Houdini major.minor version to target when auto-detecting (default: {DEFAULT_VERSION})')
    parser.add_argument('--lang', choices=('en', 'zh'), default=None,
                        help='Optional persistent UI language override (en or zh). Defaults to system/Houdini locale.')
    parser.add_argument('--uninstall', action='store_true',
                        help='Remove the installed package JSON file.')
    args = parser.parse_args()

    houdini_dir = args.houdini_dir.expanduser() if args.houdini_dir else detect_houdini_dir(args.version)
    packages_dir = houdini_dir / 'packages'
    package_file = packages_dir / PACKAGE_NAME

    if args.uninstall:
        if package_file.exists():
            package_file.unlink()
            print(f'Removed: {package_file}')
        else:
            print(f'Not installed: {package_file}')
        return 0

    packages_dir.mkdir(parents=True, exist_ok=True)
    payload = build_package(ROOT, args.lang)
    package_file.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    print(f'Installed: {package_file}')
    print(f'Plugin root: {ROOT}')
    if args.lang:
        print(f'UI language: {args.lang}')
    print('Restart Houdini to load mm_layer, mm_stage, and the Motion Mixer v2 / MM Box Python Panels.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
