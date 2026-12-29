// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
// Wake policy documented by IcelandBacklight.cpp. Unsigned subtraction handles wrap.
static inline bool lid_backlight_wake_ready(bool counted, uint32_t base,
                                           uint32_t current, uint64_t elapsed_ms)
{
    return counted ? (current - base >= 2u || (current != base && elapsed_ms >= 100u) || elapsed_ms >= 1500u)
                   : elapsed_ms >= 600u;
}
