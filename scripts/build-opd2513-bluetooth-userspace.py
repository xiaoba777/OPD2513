#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage signed macOS 27.3 Bluetooth userland (bluetoothd, BlueTool, QcaBTType0) and OPD2513 BT firmware."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

BOARD = Path(os.environ.get('UNIXNU_DEVICE') or Path(__file__).resolve().parents[1]).resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('target', choices=('macos27',))
    parser.add_argument('--os-root', type=Path, required=True)
    parser.add_argument('--component', type=Path, help='resolved QcaBluetooth checkout')
    parser.add_argument('--pagesize', choices=('4096', '16384'), default=os.environ.get('UNIXNU_PAGE_SIZE', '4096'))
    args = parser.parse_args()

    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / 'report.json').unlink(missing_ok=True)

    sheng_dir = Path(os.environ.get('SHENG_DIR', str(BOARD.parent / 'UniXNU-sheng'))).resolve()
    component = (args.component or Path(os.environ.get('QCA_BLUETOOTH_DIR', str(sheng_dir / 'drivers/QcaBluetooth')))).resolve()
    if not (component / 'include/qbt.h').is_file():
        parser.error(f'QcaBluetooth module directory missing: {component}')

    inputs_dir = Path(os.environ.get('OPD2513_INPUTS_DIR', str(BOARD.parents[1] / 'inputs'))).resolve()
    bt_src = inputs_dir / 'bt-fw'
    bt_dst = out / 'firmware/bt'
    shutil.rmtree(bt_dst, ignore_errors=True)
    bt_dst.mkdir(parents=True)
    fw_files = {}
    for name in ('brhbtfw20.tlv', 'brhbtnv20.bin'):
        src = bt_src / name
        if not src.is_file():
            raise SystemExit(f'Missing owner Bluetooth firmware blob: {src}')
        dst = bt_dst / name
        shutil.copyfile(src, dst)
        fw_files[name] = {
            'bytes': dst.stat().st_size,
            'sha256': hashlib.sha256(dst.read_bytes()).hexdigest(),
        }

    userland = out / 'userland'
    subprocess.run([
        sys.executable, str(component / 'tools/build-userland.py'), str(userland),
        '--bluetoothd', str(args.os_root / 'usr/sbin/bluetoothd'),
        '--os', args.target, '--pagesize', args.pagesize,
    ], check=True)

    report = json.loads((userland / 'report.json').read_text(encoding='utf-8'))
    report['directories'] = {
        'sbin': 'userland/bin',
        'lib': 'userland/lib',
        'firmware/bt': 'firmware/bt',
    }
    report['firmware'] = {'firmware_prefix': 'firmware/bt', 'files': fw_files}
    marker = {
        'native_input_sha256': report['native_input_sha256'],
        'files': {name: item['sha256'] for name, item in report['files'].items()},
    }
    (userland / 'bin/QcaBluetooth.runtime').write_text(json.dumps(marker, sort_keys=True) + '\n', encoding='utf-8')
    report['runtime_marker_sha256'] = hashlib.sha256((userland / 'bin/QcaBluetooth.runtime').read_bytes()).hexdigest()
    (out / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(f'Staged OPD2513 Bluetooth runtime + brhbtfw20 firmware: {out}')


if __name__ == '__main__':
    main()
