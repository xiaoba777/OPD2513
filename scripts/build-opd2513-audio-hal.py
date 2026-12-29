#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build OPD2513 macOS CoreAudio HAL bundle (ShengAudio.driver with PadAudio EQ)."""
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BOARD = Path(os.environ.get('UNIXNU_DEVICE') or Path(__file__).resolve().parents[1]).resolve()


def main():
    if len(sys.argv) not in (2, 3):
        raise SystemExit('usage: build-opd2513-audio-hal.py OUTDIR [TARGET]')
    out = Path(sys.argv[1]).resolve()
    target = sys.argv[2] if len(sys.argv) == 3 else 'arm64e-apple-macos26.0'
    sheng_dir = Path(os.environ.get('SHENG_DIR', str(BOARD.parent / 'UniXNU-sheng'))).resolve()
    abi_dir = sheng_dir / 'package'
    if not (abi_dir / 'ShengAudioAbi.h').is_file():
        raise SystemExit(f'Missing ShengAudioAbi.h in {abi_dir}')
    info_src = sheng_dir / 'hal/Info.plist'
    if not info_src.is_file():
        raise SystemExit(f'Missing {info_src}')

    mac_sdk = subprocess.check_output(['xcrun', '--sdk', 'macosx', '--show-sdk-path'], text=True).strip()
    bundle = out / 'ShengAudio.driver'
    shutil.rmtree(bundle, ignore_errors=True)
    contents = bundle / 'Contents'
    (contents / 'MacOS').mkdir(parents=True)
    executable = contents / 'MacOS/ShengAudio'

    with tempfile.TemporaryDirectory() as tmp:
        headers = Path(tmp) / 'CoreAudio'
        headers.mkdir()
        for name in ('AudioServerPlugIn.h', 'AudioHardwareBase.h', 'AudioHardware.h'):
            (headers / name).symlink_to(Path(mac_sdk) / 'System/Library/Frameworks/CoreAudio.framework/Headers' / name)
        subprocess.run([
            'xcrun', 'clang', '-target', target, '-isysroot', mac_sdk,
            '-I', tmp, '-I', str(abi_dir), '-I', str(BOARD / 'tools/PadAudio'),
            '-O2', '-g0', '-Wall', '-Wextra', '-bundle', '-fvisibility=hidden',
            '-Wl,-exported_symbol,_ShengAudio_Create',
            '-framework', 'CoreFoundation', '-framework', 'IOKit',
            str(BOARD / 'tools/PadAudio/ShengAudioPlugIn_eq.c'),
            '-o', str(executable),
        ], check=True)

    info = plistlib.loads(info_src.read_bytes())
    info['CFBundleSupportedPlatforms'] = ['MacOSX']
    info.pop('MinimumOSVersion', None)
    m = re.search(r'macos([0-9.]+)', target)
    info['LSMinimumSystemVersion'] = m.group(1) if m else '15.0'
    (contents / 'Info.plist').write_bytes(plistlib.dumps(info))

    pagesize = os.environ.get('UNIXNU_PAGE_SIZE', '4096')
    if pagesize not in ('4096', '16384'):
        raise SystemExit(f'UNIXNU_PAGE_SIZE must be 4096 or 16384, got {pagesize!r}')
    subprocess.run([
        'codesign', '--force', '--sign', '-', '--pagesize', pagesize,
        '--identifier', 'org.unixnu.sheng.audio', str(bundle),
    ], check=True)
    subprocess.run(['codesign', '--verify', '--strict', str(bundle)], check=True)
    detail = subprocess.run(
        ['codesign', '--display', '--verbose=4', str(bundle)],
        capture_output=True, text=True, check=True,
    ).stderr
    cdhash = re.search(r'^CDHash=([0-9a-f]{40})$', detail, re.M).group(1)
    (out / 'trust.json').write_text(json.dumps({'cdhash': cdhash, 'pagesize': int(pagesize)}, indent=2) + '\n', encoding='utf-8')
    print(f'{bundle} CDHash {cdhash} (pagesize={pagesize})')


if __name__ == '__main__':
    main()
