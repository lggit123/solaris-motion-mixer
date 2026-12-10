#!/usr/bin/env python3
"""Run the self-contained headless test suite in both English and Chinese locales."""
from __future__ import annotations

import glob
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def find_hython() -> str:
    env_hython = os.environ.get('HYTHON')
    if env_hython and Path(env_hython).exists():
        return env_hython
    hfs = os.environ.get('HFS')
    exe = 'hython.exe' if platform.system() == 'Windows' else 'hython'
    if hfs:
        cand = Path(hfs) / 'bin' / exe
        if cand.exists():
            return str(cand)
    which = shutil.which(exe)
    if which:
        return which
    patterns = (
        ['/opt/hfs22.*/bin/hython', '/opt/hfs*/bin/hython'] if platform.system() == 'Linux' else
        ['/Applications/Houdini/Houdini22.*/Frameworks/Houdini.framework/Versions/Current/Resources/bin/hython']
        if platform.system() == 'Darwin' else
        ['C:/Program Files/Side Effects Software/Houdini 22.*/bin/hython.exe']
    )
    for pattern in patterns:
        matches = sorted(glob.glob(pattern), reverse=True)
        if matches:
            return matches[0]
    raise RuntimeError('hython not found. Set HYTHON=/path/to/hython or HFS=/path/to/houdini.')


def main():
    hython = find_hython()
    ver = subprocess.run([hython, '-c', 'import hou; print(hou.applicationVersionString())'],
                         text=True, capture_output=True)
    ver_str = ver.stdout.strip().splitlines()[-1] if ver.returncode == 0 and ver.stdout.strip() else 'unknown'
    print(f'Using hython: {hython} (Houdini {ver_str})', flush=True)

    failed = False
    prefs = tempfile.TemporaryDirectory(prefix='mmv2-public-prefs-')
    try:
        for locale in ('C', 'zh_CN.UTF-8'):
            env = os.environ.copy()
            for key in ('LANGUAGE', 'LC_ALL', 'LC_MESSAGES', 'MOTION_MIXER_V2_LANG'):
                env.pop(key, None)
            env.update(
                LANG=locale,
                QT_QPA_PLATFORM='offscreen',
                HOUDINI_USER_PREF_DIR=str(Path(prefs.name) / '__HVER__'),
                HOUDINI_PATH=os.pathsep.join((str(ROOT / 'houdini'), '&')),
                PYTHONPATH=os.pathsep.join((str(ROOT / 'src'), str(ROOT))),
            )
            print(f'\n=== {locale} ===', flush=True)
            result = subprocess.run(
                [hython, '-m', 'unittest', 'discover', '-s', str(ROOT / 'tests'), '-p', 'test_*.py'],
                cwd=ROOT,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            for line in result.stdout.splitlines():
                if line.startswith(('Ran ', 'OK', 'FAILED', 'ERROR:', 'FAIL:')):
                    print(line)
            if result.returncode:
                print(result.stdout, file=sys.stderr)
                failed = True
    finally:
        prefs.cleanup()
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
