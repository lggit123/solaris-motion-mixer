#!/usr/bin/env python3
"""Cross-platform Houdini package installer for Solaris Motion Mixer.

Compatible with Python 3.8+ (including macOS default Python 3.9 and Houdini hython).

Usage:
  python3 install.py                          # Auto-detect Houdini 22.0 user dir (link in place)
  python3 install.py --copy                   # Copy plugin into Houdini packages/ (safe to delete Downloads)
  python3 install.py --lang zh                # Force Chinese UI (or --lang en / --lang auto)
  python3 install.py --houdini-dir ~/houdini22.0
  python3 install.py --uninstall
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import sys

ROOT = Path(__file__).resolve().parent
PACKAGE_NAME = 'solaris_motion_mixer.json'
COPIED_DIR_NAME = 'solaris-motion-mixer'
DEFAULT_VERSION = '22.0'
COPY_ITEMS = ('houdini', 'python_panels', 'src', 'LICENSE', 'README.md', 'README_zh.md')


def detect_houdini_dir(version: str) -> Path:
    env_dir = os.environ.get('HOUDINI_USER_PREF_DIR')
    if env_dir:
        return Path(env_dir.replace('__HVER__', version)).expanduser().resolve()
    home = Path.home()
    system = platform.system()
    if system == 'Windows':
        return (home / 'Documents' / f'houdini{version}').resolve()
    if system == 'Darwin':
        return (home / 'Library' / 'Preferences' / 'houdini' / version).resolve()
    return (home / f'houdini{version}').resolve()


def _existing_lang(pkg_file: Path) -> str | None:
    if not pkg_file.exists():
        return None
    try:
        data = json.loads(pkg_file.read_text(encoding='utf-8'))
        for item in data.get('env', ()):
            if isinstance(item, dict) and 'MOTION_MIXER_V2_LANG' in item:
                val = item['MOTION_MIXER_V2_LANG']
                return val if isinstance(val, str) and val in ('en', 'zh') else None
    except Exception:
        return None
    return None


def build_package(root_expr: str, lang: str | None) -> dict:
    env = [
        {'MOTION_MIXER_V2_ROOT': root_expr},
        {'PYTHONPATH': {'value': '$MOTION_MIXER_V2_ROOT/src', 'method': 'append'}},
        {'HOUDINI_PYTHON_PANEL_PATH': {'value': '$MOTION_MIXER_V2_ROOT/python_panels', 'method': 'append'}},
    ]
    if lang in ('en', 'zh'):
        env.append({'MOTION_MIXER_V2_LANG': lang})
    return {
        'enable': True,
        'env': env,
        'path': '$MOTION_MIXER_V2_ROOT/houdini',
    }


def _copy_plugin(dest: Path) -> None:
    if dest.resolve() == ROOT.resolve():
        return
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for name in COPY_ITEMS:
        src = ROOT / name
        if not src.exists():
            continue
        dst = dest / name
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        else:
            shutil.copy2(src, dst)


def main() -> int:
    parser = argparse.ArgumentParser(description='Install or uninstall Solaris Motion Mixer Houdini package.')
    parser.add_argument('--houdini-dir', type=Path, default=None,
                        help='Houdini user preference directory (e.g. ~/houdini22.0 or ~/Documents/houdini22.0)')
    parser.add_argument('--version', default=DEFAULT_VERSION,
                        help=f'Houdini major.minor version to target when auto-detecting (default: {DEFAULT_VERSION})')
    parser.add_argument('--lang', choices=('en', 'zh', 'auto'), default=None,
                        help='Persistent UI language override (en, zh, or auto to follow system/Houdini locale). '
                             'Omit to preserve any existing setting.')
    parser.add_argument('--copy', action='store_true',
                        help='Copy plugin files into <houdini-dir>/packages/solaris-motion-mixer so the '
                             'downloaded folder can be moved or deleted.')
    parser.add_argument('--uninstall', action='store_true',
                        help='Remove the installed package JSON (and copied folder if installed with --copy).')
    args = parser.parse_args()

    if args.houdini_dir is not None:
        houdini_dir = args.houdini_dir.expanduser().resolve()
        if not houdini_dir.exists() and not args.uninstall:
            print(f'Note: target directory does not exist yet and will be created: {houdini_dir}')
    else:
        houdini_dir = detect_houdini_dir(args.version)

    packages_dir = houdini_dir / 'packages'
    pkg_file = packages_dir / PACKAGE_NAME
    copied_dir = packages_dir / COPIED_DIR_NAME

    if args.uninstall:
        removed = False
        if pkg_file.exists():
            pkg_file.unlink()
            print(f'Removed: {pkg_file}')
            removed = True
        if copied_dir.exists() and copied_dir.resolve() != ROOT.resolve():
            shutil.rmtree(copied_dir)
            print(f'Removed copied plugin: {copied_dir}')
            removed = True
        if not removed:
            print(f'Nothing to remove at {pkg_file}')
        return 0

    if not (ROOT / 'houdini' / 'otls' / 'motion_mixer_v2.hda').exists():
        print(f'Error: HDA not found under {ROOT / "houdini/otls"}', file=sys.stderr)
        return 1

    if args.lang == 'auto':
        lang = None
    elif args.lang is not None:
        lang = args.lang
    else:
        lang = _existing_lang(pkg_file)

    packages_dir.mkdir(parents=True, exist_ok=True)
    if args.copy:
        _copy_plugin(copied_dir)
        root_expr = f'$HOUDINI_PACKAGE_PATH/{COPIED_DIR_NAME}'
        install_note = f'Copied plugin files to: {copied_dir} (safe to move/delete source folder)'
    else:
        root_expr = ROOT.resolve().as_posix()
        install_note = f'Linked in place to: {root_expr} (keep this folder in place, or re-run with --copy)'

    data = build_package(root_expr, lang)
    pkg_file.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'Installed: {pkg_file}')
    print(install_note)
    if lang:
        print(f'Language override: {lang}')
    else:
        print('Language: auto (follows Houdini / OS locale)')
    print('Restart Houdini to load Solaris Motion Mixer.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
