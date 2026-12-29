#!/usr/bin/env python3
"""Pack an additional Android boot header v4 image for OPD2513 using the uefi-iceland embedded FAT trailer.

Why this exists:
  On SM8850 Android 16 (boot header v4), the OnePlus ABL can replace or drop the boot ramdisk slot during
  `fastboot boot` (upstream iceland issue #3). The official uefi-iceland tree carries a dedicated transport
  for this case (uefi-iceland commits 82bc5b39 and d7dc7933):
    - Uncompressed kernel stream = BootShim + SILICIUM_UEFI.fd + trailer
    - trailer = u64le magic "OPD2513P" (0x4F50443235313350) + u64le FAT size + raw FAT bytes
    - BootShim.S stores &(_Payload + FD_SIZE) (the trailer address) into the cookie at FD_BASE+FD_SIZE
      (0xC6C00000), and Opd2513UfsLogDxe's PublishEmbeddedPayload() publishes it as read-only FAT BlockIo.
    - The Android v4 ramdisk slot is left empty so ABL cannot clobber it.

This script reuses core `scripts/unixnu/bootimg.py` helpers for the BootShim binary, FD config and DTB
patching, then builds and round-trip-verifies boot-opd2513-embedded.img. It never touches any partition.
"""
import argparse
import gzip
import json
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

MAGIC_U64 = 0x4F50443235313350  # b'OPD2513P' little-endian


def verify_embedded(image: bytes, shim: bytes, fd: bytes, fat_padded: bytes, dtb: bytes, pagesize: int, header_version: int, compression: str):
    if image[:8] != b'ANDROID!':
        raise SystemExit('output is not an ANDROID! boot image')
    version = struct.unpack_from('<I', image, 40)[0]
    if version != header_version:
        raise SystemExit(f'boot header version {version} != {header_version}')
    kernel_size, ramdisk_size, _, header_size = struct.unpack_from('<4I', image, 8)
    page = pagesize
    start = page * max(1, -(-header_size // page))
    ramdisk_start = start + page * (-(-kernel_size // page))
    kernel = image[start:start + kernel_size]
    if ramdisk_size != 0:
        raise SystemExit(f'expected empty Android ramdisk slot, got {ramdisk_size} bytes')
    if compression == 'gzip':
        unpacker = zlib.decompressobj(16 + zlib.MAX_WBITS)
        plain = unpacker.decompress(kernel)
        if not unpacker.eof or unpacker.unused_data != dtb:
            raise SystemExit('gzip stream / appended DTB round-trip failed')
    else:
        if not kernel.endswith(dtb):
            raise SystemExit('uncompressed kernel does not end with DTB')
        plain = kernel[:-len(dtb)]
    trailer_offset = len(shim) + len(fd)
    if plain[:trailer_offset] != shim + fd:
        raise SystemExit('BootShim + FD prefix mismatch')
    magic, size = struct.unpack_from('<QQ', plain, trailer_offset)
    body = plain[trailer_offset + 16:]
    if magic != MAGIC_U64 or body != fat_padded or size != len(fat_padded):
        raise SystemExit('embedded OPD2513P trailer round-trip mismatch')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--core', type=Path, required=True, help='UniXNU core checkout')
    parser.add_argument('--uefi', type=Path, required=True, help='Patched uefi-iceland checkout')
    parser.add_argument('--board', type=Path, required=True, help='Board repository checkout')
    parser.add_argument('--fd', type=Path, help='Built SILICIUM_UEFI.fd (default: firmware.fd_path from core)')
    parser.add_argument('--payload', type=Path, help='Built payload.img (default: payload.paths from core)')
    parser.add_argument('--target', choices=('DEBUG', 'RELEASE'), default='DEBUG', help='UEFI build target (default: DEBUG)')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    sys.path.insert(0, str(args.core.resolve() / 'scripts'))
    from unixnu import bootimg as core_bootimg
    from unixnu import firmware as core_firmware
    from unixnu import payload as core_payload
    from unixnu.cli import parser as cli_parser
    from unixnu.config import Context

    ctx = Context(cli_parser().parse_args(['status', '-D', str(args.board.resolve()), '--json']))
    uefi = args.uefi.resolve()
    image_cfg, base, size, requires_header, toml_cfg = core_bootimg.settings(ctx, uefi)
    target = args.target or ctx.args.target or 'DEBUG'
    fd_path = args.fd.resolve() if args.fd else core_firmware.fd_path(ctx, uefi, target)
    fat_path = args.payload.resolve() if args.payload else core_payload.paths(ctx)[1]
    for p in (fd_path, fat_path):
        if not p.is_file():
            raise SystemExit(f'missing input: {p} (run ./unixnu release first)')

    # DTB: use payload/kernel.macho.adt companion DTB if core produced one, else compile via devicetree helper.
    from unixnu import devicetree
    dtb_path = devicetree.compile_hardware(ctx)
    dtb_raw = Path(dtb_path).read_bytes()
    nodes = ctx.board.get('bootimg', {}).get('dtb_node', [])
    fat = fat_path.read_bytes()

    if len(fat) % 512 or len(fat) < 512 or len(fat) > 512 * 1024 * 1024:
        raise SystemExit(f'payload FAT size invalid (must be 512-aligned and <512 MiB): {len(fat)}')

    with tempfile.TemporaryDirectory(prefix='opd2513-boot-') as tmp:
        scratch = Path(tmp)
        shim = core_bootimg.compile_shim(uefi, base, size, requires_header, scratch)
        dtb = core_bootimg.patch_dtb(dtb_raw, nodes, scratch)

        # Include the appended trailer inside the ARM64 header image_size so ABL copies the whole span.
        fd_bytes = fd_path.read_bytes()
        if size is not None and len(fd_bytes) != size:
            raise SystemExit(f'firmware volume is {len(fd_bytes):#x} bytes, config says {size:#x}')
        kernel_blob = bytearray(shim)
        orig_image_size = struct.unpack_from('<Q', kernel_blob, 16)[0]
        fat_padded = fat + b'\0' * ((-len(fat)) & 0xFFF)
        trailer = struct.pack('<QQ', MAGIC_U64, len(fat_padded)) + fat_padded
        new_image_size = len(kernel_blob) + len(fd_bytes) + len(trailer)
        struct.pack_into('<Q', kernel_blob, 16, new_image_size)
        shim = bytes(kernel_blob)
        combined = shim + fd_bytes + trailer

        header_version = int(image_cfg.get('header_version', 4))
        pagesize = int(image_cfg.get('pagesize', 4096))
        compression = str(image_cfg.get('kernel_compression', 'gzip')).lower()
        kernel = (gzip.compress(combined, mtime=0) if compression == 'gzip' else combined) + dtb
        kernel_path = scratch / 'Image-opd2513-embedded'
        kernel_path.write_bytes(kernel)
        empty_ramdisk = scratch / 'empty-ramdisk'
        empty_ramdisk.write_bytes(b'')

        mkbootimg = uefi / 'Resources/Scripts/mkbootimg.py'
        out = args.output.resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(mkbootimg), '--kernel', str(kernel_path),
               '--ramdisk', str(empty_ramdisk), '-o', str(out)]
        flags = ('header_version', 'os_version', 'os_patch_level', 'cmdline') if header_version >= 3 else core_bootimg.MKBOOTIMG_FLAGS
        for key in flags:
            if key in image_cfg:
                cmd += [f'--{key}', str(image_cfg[key])]
        subprocess.run(cmd, check=True)

        verify_embedded(out.read_bytes(), shim, fd_bytes, fat_padded, dtb, pagesize, header_version, compression)

    import hashlib
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    report = {
        'output': str(out),
        'bytes': out.stat().st_size,
        'sha256': digest,
        'header_version': header_version,
        'pagesize': pagesize,
        'ramdisk_slot_bytes': 0,
        'transport': 'uefi-iceland BootShim OPD2513P trailer after FD (Opd2513UfsLogDxe BlockIo)',
        'fat_bytes': len(fat),
        'fat_padded_bytes': len(fat_padded),
        'image_size_field_before': orig_image_size,
        'image_size_field_after': new_image_size,
        'trailer_offset_from_payload': len(fd_bytes),
        'fd_sha256': hashlib.sha256(fd_bytes).hexdigest(),
        'payload_sha256': hashlib.sha256(fat).hexdigest(),
        'hardware_tested': False,
    }
    out.with_suffix('.json').write_text(json.dumps(report, indent=2) + '\n')
    print(f'OK {out}: {report["bytes"]} bytes sha256 {digest}')


if __name__ == '__main__':
    main()
