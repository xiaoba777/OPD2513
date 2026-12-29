#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage OPD2513 WCN7860 (Peach) native wpa_supplicant, LaunchDaemon, and owner BDF/regdb."""
import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

BOARD = Path(os.environ.get('UNIXNU_DEVICE') or Path(__file__).resolve().parents[1]).resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('target', choices=('macos27',))
    parser.add_argument('--page-size', choices=('4096', '16384'), default=os.environ.get('UNIXNU_PAGE_SIZE', '4096'))
    args = parser.parse_args()

    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / 'report.json').unlink(missing_ok=True)

    sheng_dir = Path(os.environ.get('SHENG_DIR', str(BOARD.parent / 'UniXNU-sheng'))).resolve()
    component = Path(os.environ.get('ATH12K_WIFI_DIR', str(sheng_dir / 'drivers/Ath12kWifi'))).resolve()
    inputs_dir = Path(os.environ.get('OPD2513_INPUTS_DIR', str(BOARD.parents[1] / 'inputs'))).resolve()
    fw_src = inputs_dir / 'wifi-fw/peach'

    fw_dst = out / 'firmware'
    shutil.rmtree(fw_dst, ignore_errors=True)
    fw_dst.mkdir(parents=True)
    for name in ('bdwlan.elf', 'regdb.bin'):
        src = fw_src / name
        if not src.is_file():
            raise SystemExit(f'Missing owner Wi-Fi firmware blob: {src}')
        shutil.copyfile(src, fw_dst / name)

    subprocess.run([sys.executable, str(component / 'tools/build-supplicant.py'), '--target', 'macos'], check=True)
    for name in ('bin', 'etc/wifi', 'daemons'):
        (out / name).mkdir(parents=True, exist_ok=True)
    binary = out / 'bin/unixnu-wpa_supplicant'
    shutil.copy2(component / 'out/wpa-macos/bin/wpa_supplicant', binary)
    binary.chmod(0o755)
    entitlements = out / 'entitlements.plist'
    entitlements.write_bytes(plistlib.dumps({}))
    subprocess.run([
        'codesign', '--force', '--sign', '-', '--pagesize', args.page_size,
        '--identifier', 'org.unixnu.wifi.supplicant', '--entitlements', str(entitlements), str(binary),
    ], check=True)
    subprocess.run(['codesign', '--verify', '--strict', str(binary)], check=True)
    detail = subprocess.run(
        ['codesign', '--display', '--verbose=4', str(binary)],
        check=True, capture_output=True, text=True,
    ).stderr
    match = re.search(r'^CDHash=([0-9a-f]{40})$', detail, re.M)
    if not match:
        raise SystemExit('Signed unixnu-wpa_supplicant has no CDHash')

    (out / 'etc/wifi/wpa_supplicant.conf').write_text(
        '# Networks arrive from the native Wi-Fi control channel.\nap_scan=1\n',
        encoding='utf-8',
    )
    job = {
        'Label': 'org.unixnu.wifi.supplicant',
        'ProgramArguments': [
            '/private/var/ngpu/bin/unixnu-wpa_supplicant', '-Dsheng', '-ien0',
            '-c/private/var/ngpu/etc/wifi/wpa_supplicant.conf', '-q', '-s',
        ],
        'RunAtLoad': True,
        'KeepAlive': True,
        'ThrottleInterval': 3,
        'UserName': 'root',
        'Umask': 0o77,
        'ProcessType': 'Interactive',
    }
    (out / 'daemons/org.unixnu.wifi.supplicant.plist').write_bytes(plistlib.dumps(job))

    files = [
        p for name in ('bin', 'etc/wifi', 'daemons', 'firmware')
        for p in sorted((out / name).rglob('*')) if p.is_file()
    ]
    report = {
        'built': True,
        'target': args.target,
        'cdhash': match[1],
        'hardware_verified': False,
        'firmware_prefix': 'firmware/wifi/peach',
        'daemons_prefix': 'Library/LaunchDaemons',
        'files': {str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'supplicant': json.loads((component / 'out/wpa-macos/report.json').read_text(encoding='utf-8')),
    }
    (out / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(f'Staged signed OPD2513 Wi-Fi service: {out}; CDHash {match[1]}')


if __name__ == '__main__':
    main()
