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
