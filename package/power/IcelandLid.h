// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// OPD2513 BU52053NVX, GPIO98. Input only. Keep firmware mux and bias intact.
struct IcelandLid {
    enum : uint32_t { Unknown=0, Open=1, Closed=2 };
    static constexpr uint32_t pin=98, intid=32+208, owned=0x79fu;
    static bool input(uint32_t ctl) {
        // On eGPIO-capable pads bit 12 must indicate TLMM ownership.
        return !(ctl & (0x3cu | 0x200u)) && (!(ctl & 0x800u) || (ctl & 0x1000u));
    }
    static bool occupied(uint32_t cfg) { return (cfg & 0x81u) != 0; }
    static bool otherAp(uint32_t cfg) { return (cfg & 0x701u) == 0x301u; }
    // GPIO interrupt to AP. Level high if already closed, including a
    // reopen during the suspend handoff. Otherwise watch both edges.
    static uint32_t config(uint32_t saved, bool closed) {
        return (saved & ~owned) | (closed ? 0x312u : 0x31eu);
    }
    uint32_t stable=Unknown, pending=Unknown;
    uint64_t since=0;
    // Never sleep from a low or floating line at boot. Only after observing
    // an open cover and validating the return path may a close reach IOPM.
    uint32_t observe(uint64_t now, uint32_t level, bool ready) {
        if (level == Unknown || !ready) { pending=Unknown; return Unknown; }
        if (level != pending) { pending=level; since=now; return Unknown; }
        if (stable == level || (level == Closed && stable != Open)) return Unknown;
        if (now - since < (level == Closed ? 90u : 30u)) return Unknown;
        stable=level;
        return stable;
    }
};
