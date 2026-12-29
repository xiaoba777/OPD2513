# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build helper for the OPD2513 pogo-pin keyboard."""


def build_pogo_objects(*, pkg, out, compile_cpp):
    pogo_dir = pkg / 'pogo'
    pogo_out = out / 'pogo'
    pogo_out.mkdir(parents=True, exist_ok=True)

    probe_obj = pogo_out / 'IcelandPogoKeyboard.o'
    compile_cpp(pogo_dir / 'IcelandPogoKeyboard.cpp', probe_obj)
    print('SUCCESS IcelandPogoKeyboard GENI-SE4/OWB + HID: 1 object')
    return [probe_obj]
