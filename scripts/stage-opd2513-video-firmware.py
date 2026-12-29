#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage owner OPD2513 Iris VPU 4.0 firmware (vpu40_2v.mbn) into the runtime addon."""
import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

BOARD = Path(os.environ.get('UNIXNU_DEVICE') or Path(__file__).resolve().parents[1]).resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()

    out = args.output.resolve()
    inputs_dir = Path(os.environ.get('OPD2513_INPUTS_DIR', str(BOARD.parents[1] / 'inputs'))).resolve()
    src = inputs_dir / 'video-fw/vpu40_2v.mbn'
    if not src.is_file():
        raise SystemExit(f'Missing owner Iris VPU firmware blob: {src}')
    dst_dir = out / 'video'
    shutil.rmtree(dst_dir, ignore_errors=True)
    dst_dir.mkdir(parents=True)
    dst = dst_dir / 'vpu40_2v.mbn'
    shutil.copyfile(src, dst)
    report = {
        'firmware_prefix': 'firmware/video',
        'directory': 'video',
        'files': {
            'vpu40_2v.mbn': {
                'bytes': dst.stat().st_size,
                'sha256': hashlib.sha256(dst.read_bytes()).hexdigest(),
            }
        },
    }
    (out / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(f'Staged OPD2513 Iris VPU firmware: {dst}')


if __name__ == '__main__':
    main()
