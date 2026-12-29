#!/usr/bin/env python3
"""Cross-compile arm64e macOS 27.3 一加平板3Pro控制台.app (PadMonitor) on Linux/WSL2."""
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = Path('/home/hai/unixnu-out/iceland/pad-monitor-build')
SDK = Path('/home/hai/droidvm-build/macos/toolchains/sdks/MacOSX26.1.sdk')
CLANG = '/opt/unixnu-linux/llvm/bin/clang'
LD64 = '/opt/unixnu-linux/CommandLineTools/usr/bin/ld'
LD64_STUB = '/home/hai/droidvm-build/macos/.build-env/llvm/LLVM-21.1.8-Linux-X64/bin/ld64.lld'
NM = '/opt/unixnu-linux/CommandLineTools/usr/bin/nm'
STRIP = '/opt/unixnu-linux/CommandLineTools/usr/bin/strip'

sys.path.insert(0, os.environ.get('UNIXNU_TOOLS_HELPERS', str(ROOT)))
import tbd_to_stub_dylibs
import build_bluetool_macos27 as bt_build


def build_stubs(obj: Path, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    needed = {l.strip() for l in subprocess.check_output([NM, '-u', str(obj)], text=True).splitlines() if l.strip()}
    defined = {l.split()[-1] for l in subprocess.check_output([NM, '-g', '-U', str(obj)], text=True).splitlines() if len(l.split()) >= 3}
    needed -= defined

    tbds = [
        SDK / 'usr/lib/libSystem.B.tbd',
        SDK / 'usr/lib/libobjc.A.tbd',
        SDK / 'System/Library/Frameworks/CoreFoundation.framework/CoreFoundation.tbd',
        SDK / 'System/Library/Frameworks/Foundation.framework/Foundation.tbd',
        SDK / 'System/Library/Frameworks/AppKit.framework/AppKit.tbd',
        SDK / 'System/Library/Frameworks/CoreGraphics.framework/CoreGraphics.tbd',
        SDK / 'System/Library/Frameworks/CoreAudio.framework/CoreAudio.tbd',
        SDK / 'System/Library/Frameworks/QuartzCore.framework/QuartzCore.tbd',
        SDK / 'System/Library/Frameworks/IOKit.framework/IOKit.tbd',
    ]
    tbds = [p for p in tbds if p.is_file()]
    sym_map = tbd_to_stub_dylibs.collect_tbd_symbols(tbds)
    libsystem_extra = {'_memmove', '_memcpy', '_memset', '_bzero', '_strlen', '_strcmp', '_strstr', '_strlcpy', '_strncmp'}
    by_lib = {}
    missing = []
    for s in sorted(needed):
        if s == '___dso_handle':
            continue
        lk = '_objc_msgSend' if s.startswith('_objc_msgSend$') else s
        if lk in sym_map:
            inst, _, _, is_data = sym_map[lk]
            by_lib.setdefault(inst, []).append((lk, is_data))
        elif lk in libsystem_extra:
            by_lib.setdefault('/usr/lib/libSystem.B.dylib', []).append((lk, False))
        else:
            missing.append(s)
    if missing:
        print(f'[WARN] unresolved: {missing[:20]}')

    dylibs = []
    for idx, (inst, syms) in enumerate(sorted(by_lib.items(), key=lambda kv: (0 if 'libSystem' in kv[0] else 1, kv[0]))):
        seen = {s: d for s, d in syms}
        stem = Path(inst).name.replace('.dylib', '')
        s_f, o_f, d_f = out_dir / f's{idx}_{stem}.S', out_dir / f's{idx}_{stem}.o', out_dir / f's{idx}_{stem}.dylib'
        lines = []
        for s, is_data in sorted(seen.items()):
            q = f'"{s}"' if any(c in s for c in '$.@+-') else s
            lines += (['.data', '.p2align 3', f'.globl {q}', f'{q}:', '.quad 0'] if is_data
                      else ['.text', '.p2align 2', f'.globl {q}', f'{q}:', 'ret'])
        s_f.write_text('\n'.join(lines) + '\n')
        subprocess.run([CLANG, '-target', 'arm64e-apple-macos26.1', '-c', str(s_f), '-o', str(o_f)], check=True)
        subprocess.run([LD64_STUB, '-dylib', '-arch', 'arm64e', '-platform_version', 'macos', '26.1.0', '26.1',
                        '-install_name', inst, '-compatibility_version', '1.0.0', '-current_version', '1.0.0',
                        str(o_f), '-o', str(d_f)], check=True)
        raw = bytearray(d_f.read_bytes())
        struct.pack_into('<I', raw, 8, 0x80000002)
        d_f.write_bytes(bytes(raw))
        dylibs.append(d_f)
        print(f'  STUB {inst} ({len(seen)} syms)')
    return dylibs


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    obj = OUT / 'main.o'
    subprocess.run([
        CLANG, '-target', 'arm64e-apple-macos26.1', '-isysroot', str(SDK),
        '-Os', '-fobjc-arc', '-Wall', '-Wextra',
        '-c', str(ROOT / 'main.m'), '-o', str(obj),
    ], check=True)
    stubs = build_stubs(obj, OUT / 'tbd-stubs')
    exe = OUT / 'PadMonitor'
    subprocess.run([
        LD64, '-arch', 'arm64e', '-execute',
        '-platform_version', 'macos', '26.1.0', '26.1',
        str(obj), *[str(s) for s in stubs],
        '-dead_strip', '-o', str(exe),
    ], check=True)
    exe.chmod(0o755)
    subprocess.run([STRIP, '-x', str(exe)], check=True)
    cdhash = bt_build.sign_exec_4k(exe, 'com.unixnu.padmonitor')
    shutil.copyfile(exe, ROOT / 'PadMonitor')
    print(f'SUCCESS: PadMonitor ({exe.stat().st_size} B) CDHash={cdhash.hex()}')


if __name__ == '__main__':
    main()
