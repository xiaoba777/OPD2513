// SPDX-License-Identifier: BSD-2-Clause-Patent
// Protocol 1: signed cumulative displacement in pad units, axis and contact phase.
// No keys, absolute touch positions or device identifiers are published.
#pragma once
#include <stdint.h>
extern "C" bool iceland_swipe_ready(void);
extern "C" void iceland_swipe_send(uint32_t value);
struct PogoSwipe {
    enum { Begin=1, Change=2, End=4, Cancel=8, Horizontal=1, Vertical=2 };
    int axis=0, distance=0, direction=0;
    bool consume=false;
    void send(int phase) {
        iceland_swipe_send((uint32_t(phase)<<20)|(uint32_t(axis)<<16)|uint16_t(distance));
    }
    void stop(bool cancel) {
        if(axis) send(cancel ? Cancel : End);
        axis=distance=direction=0;
    }
    // Scroll deltas are only integrated across identical contact sets.
    // This lets a fourth finger join without jumping the animated overview.
    bool update(unsigned active,bool same,bool blocked,int sx,int sy,int dx,int dy) {
        if (consume) {
            if (axis) {
                if (blocked || active>4 || !iceland_swipe_ready()) stop(true);
                else if (active<3) stop(false);
                else if (same) move(axis==Horizontal ? dx : -dy, Change);
            }
            if (!active) consume=false;
            return true;
        }
        if (!same || blocked || (active!=3 && active!=4)) return false;
        int ax=sx<0?-sx:sx, ay=sy<0?-sy:sy;
        if (ax>=54 && ax*2>=ay*3) axis=Horizontal;
        else if (ay>=42 && ay*2>=ax*3) axis=Vertical;
        if (!axis) return false;
        if (!iceland_swipe_ready()) {axis=0;return false;}
        consume=true;
        int delta=axis==Horizontal?sx:-sy;
        direction=delta<0?-1:1;
        move(delta, Begin);
        return true;
    }
    void move(int delta,int phase) {
        // Saturate at both ends. Overshoot must not add dead travel on reversal.
        const int limit=axis==Vertical ? 520 : 960;
        int n=(distance+delta)*direction;
        n=(n<0?0:n>limit?limit:n)*direction;
        if(n!=distance || phase==Begin){distance=n;send(phase);}
    }
};
