#!/usr/bin/env python3
"""Run the self-contained headless test suite in both English and Chinese locales."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def find_hython() -> str:
    for candidate in (
        os.environ.get('HYTHON'),
        str(Path(os.environ['HFS']) / 'bin' / 'hython') if os.environ.get('HFS') else None,
        shutil.which('hython'),
        '/opt/hfs22.0.466/bin/hython',
    ):
        if candidate and Path(candidate).exists():
            return candidate
    raise RuntimeError('hython not found. Set HFS or HYTHON environment variable.')


def main():
    hython = find_hython()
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
                HOUDINI_PATH=f'{ROOT / "houdini"}:&',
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
