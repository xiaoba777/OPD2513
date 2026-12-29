// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>
// OPD2513 live FDT serial@1990000, GIC_SPI 586, IRQ_TYPE_LEVEL_HIGH.
constexpr uint32_t kPogoWakeIntid = 32u + 586u;

// Called with IRQs masked. Never deliver a wake keystroke as text, and
// never call HID, timers, logging or allocators from the sleep loop.
struct PogoWakeFilter {
    uint8_t data[138];
    unsigned sync, used, size;
    // Track report families only, never forward or cache a wake keystroke.
    unsigned held;
    // Counts only. Do not publish payloads, modifiers, key codes or coordinates.
    struct Reports { uint32_t invalid, valid, heartbeat, presses; } reports;
    enum State { Ignore, Released, Pressed };
    static State classify(const uint8_t *p, unsigned n, unsigned cmd) {
        // The awake parser also accepts a report with an extension.
        if (cmd == 1 && n >= 8) {
            bool key = p[0] != 0;
            for (unsigned i=2; i<8; ++i) {
                if (p[i] && p[i] <= 3) return Ignore; // HID rollover/error
                if (p[i]) key = true;
            }
            return key ? Pressed : Released;
        }
        if (cmd == 2 && n >= 4) return (p[0]|p[1]|p[2]|p[3]) ? Pressed : Released;
        if (cmd != 3 || n < 2) return Ignore;
        const unsigned count = p[n-2];
        if (count > 5 || n < 5*count+2) return Ignore;
        unsigned ids=0;
        for (unsigned i=0; i<count; ++i) {
            const uint8_t *c=p+5*i;
            if ((c[0]&3)!=3) continue;
            const unsigned id=c[0]>>4;
            if (id>=10 || (ids & (1u<<id)) ||
                (c[1]+256u*c[2])>2560 || (c[3]+256u*c[4])>1440) return Ignore;
            ids |= 1u<<id;
        }
        return ids || (p[n-1] & 3) ? Pressed : Released;
    }
    static bool input(const uint8_t *p, unsigned n, unsigned cmd) {
        return classify(p,n,cmd) == Pressed;
    }
    bool byte(uint8_t v, uint16_t (*checksum)(const uint8_t*,uint32_t)) {
        if (!used) {
            if (v==0x55) { if (sync<4) ++sync; return false; }
            if (sync==4 && (v==0xf1 || v==0xf2)) { data[used++]=v; size=0; }
            sync=0;
            return false;
        }
        data[used++]=v;
        if (used==5) {
            size=10u+v;
            if (size>sizeof(data)) { ++reports.invalid; used=0; return false; }
        }
        if (!size || used<size) return false;
        used=0;
        if (data[1]!=0xa1 || data[2]!=0xa2 || data[size-3]!=0xfe ||
            data[size-2]!=0xaa || data[size-1]!=0xaa ||
            checksum(data,size-5)!=((uint16_t(data[size-5])<<8) | data[size-4])) {
            ++reports.invalid;
            return false;
        }
        ++reports.valid;
        if (data[3]==0x2fu && data[4]>=10u && data[5]==5u && data[6]==2u) ++reports.heartbeat;
        const State state=classify(data+5,data[4],data[3]);
        if (state==Ignore) return false;
        const unsigned mask=1u<<data[3]; // classify accepts only commands 1,2,3
        if (state==Released) { held &= ~mask; return false; }
        ++reports.presses;
        held |= mask;
        return true;
    }
};
