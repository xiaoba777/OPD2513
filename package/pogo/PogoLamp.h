// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

// UART worker only. The saved user brightness never becomes the sleep target.
// A reply to an older command cannot satisfy a transition before its first TX.
struct PogoLamp {
    uint32_t epoch = 0, plug = 0, change = 0, replies = 0, attempts = 0;
    uint64_t due = 0;
    uint8_t level = 0;
    bool sent = false, initialized = false, blank = false;

    void update(uint64_t now, uint32_t seq, bool dark, uint8_t saved,
                uint32_t plugs, uint32_t changes, uint32_t acks) {
        if (initialized && epoch == seq && blank == dark && plug == plugs && change == changes) return;
        due = now + (dark ? 0 : initialized ? 50 : 300);
        epoch = seq; blank = dark; level = dark ? 0 : saved;
        plug = plugs; change = changes; replies = acks;
        sent = false; attempts = 0; initialized = true;
    }
    bool ready(uint64_t now, uint32_t acks, bool idle) const {
        return idle && attempts < 3 && now >= due && !(sent && acks != replies);
    }
    void record(uint64_t now, uint32_t acks, bool ok) {
        ++attempts;
        replies = acks; sent |= ok;
        due = now + (blank ? 24 : 400);
    }
};

// Awake handoff is a bounded, worker-only handshake. An old ACK cannot
// disarm a new attempt. Never hold up input or power-cycle a dock on timeout.
struct PogoResume {
    uint64_t due=0, until=0;
    unsigned sent=0, baseline=0;
    bool waiting=false;
    void start(uint64_t now) {
        due=now+15; until=now+550; sent=0; waiting=true;
    }
    bool request(uint64_t now, unsigned acks, bool blocked, bool idle) {
        if (blocked || now>=until || (sent && acks!=baseline)) waiting=false;
        if (!waiting || sent>=3 || now<due || !idle) return false;
        baseline=acks; ++sent; due=now+150;
        return true;
    }
};
