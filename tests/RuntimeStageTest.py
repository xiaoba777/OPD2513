# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check the generated stage script without executing any system commands."""
import ast
from pathlib import Path
import subprocess

source = Path('scripts/build-opd2513-runtime.py')
module = ast.parse(source.read_text(), filename=str(source))
stage = next(ast.literal_eval(n.value) for n in module.body if isinstance(n, ast.Assign)
             and getattr(n.targets[0], 'id', None) == 'STAGE_SCRIPT')
subprocess.run(['/bin/sh', '-n'], input=stage, text=True, check=True)
print('Runtime stage script syntax passed')

# Exercise only the log extraction fragment, with ioreg and sleep mocked out.
fragment = stage[stage.index('for attempt in 1 2 3 4 5;'):stage.index('echo "=== opd2513-stage done')]
fragment = fragment.replace('/usr/sbin/ioreg', 'mock_ioreg').replace('/bin/sleep 1', 'echo wait')
for ready in (1, 3, 6):
    mock = f'''mock_ioreg() {{
    echo '  | "OtherKey" = "ignore"'
    if [ "$attempt" -ge {ready} ]; then
        echo '  | "IcelandMetalBoot" = "page=16384 stage=5 status=0x0 registered=1"'
    fi
}}
'''
    result = subprocess.check_output(['/bin/sh', '-eu'], input=mock + fragment, text=True)
    assert result.count('wait\n') == min(ready - 1, 4)
    assert 'ignore' not in result
    expected = 'page=16384 stage=5 status=0x0 registered=1' if ready <= 5 else 'unavailable'
    assert result.splitlines()[-1] == '[iceland-gpu] metal-boot ' + expected

series = Path('patches/xnu-12377/series').read_text().splitlines()
assert 'iceland-vm16k.patch' in series
assert '-DICELAND_VM16K=1' in Path('configs/iceland_macos_defconfig').read_text()
assert "a840_dir / 'IcelandAdrenoCpu.cpp'" in Path('package/build-iceland-adreno840.py').read_text()
print('Metal boot snapshot, delayed registration, legacy kernel and VM16K wiring passed')
