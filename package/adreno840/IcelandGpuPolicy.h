// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef ICELAND_GPU_POLICY_H
#define ICELAND_GPU_POLICY_H

#include <stdint.h>

// Host-testable policy. No hardware reads, sleeps, or allocations here.
namespace iceland_gpu {

inline uint32_t clampLevel(uint32_t level, uint32_t lo, uint32_t hi) {
    return level < lo ? lo : (level > hi ? hi : level);
}

inline bool panelRate(uint32_t hz) {
    return hz == 60 || hz == 90 || hz == 120 || hz == 144;
}

inline uint32_t refreshRate(uint32_t live, uint32_t boot) {
    return panelRate(live) ? live : (panelRate(boot) ? boot : 120u);
}

// At most one panel interval while actively presenting. Preserve the longer
// idle timers and wake-on-submit/interaction paths when the display is quiet.
inline uint32_t pollMs(uint32_t mode, bool idle, uint32_t hz, bool presenting) {
    if (idle) return mode == 0 ? 60u : (mode == 1 ? 44u : 24u);
    const uint32_t normal = mode == 0 ? 16u : (mode == 1 ? 10u : 8u);
    const uint32_t period = 1000u / refreshRate(hz, 0);
    return presenting && period < normal ? period : normal;
}

struct ThermalLimits {
    int32_t emergency, cpuEmergency, warm, hot, cool, cpuCool;
};

inline ThermalLimits limitsFor(uint32_t mode, bool manualUnlock) {
    // Keep the existing sensor thresholds. A mode change cannot opt in to unlock.
    if (manualUnlock) return {1035, 1045, 1030, 1025, 1005, 1030};
    if (mode >= 2)    return {1030, 1040, 1010, 980, 930, 960};
    if (mode == 0)    return {1000, 1020, 910, 860, 820, 860};
    return {1020, 1030, 960, 910, 860, 900};
}

class ThermalCap {
public:
    ThermalCap(uint32_t lo, uint32_t hi) : low_(lo), high_(hi), current_(hi) {}
    uint32_t level() const { return current_; }

    // Input units are tenths of a degree C. One call per 500 ms.
    uint32_t sample(int32_t gpu, int32_t cpu, int32_t battery, const ThermalLimits &limits) {
        uint32_t target = high_;
        uint32_t step = 1;
        if (gpu >= limits.emergency || cpu >= limits.cpuEmergency || battery >= 445) {
            target = ceiling(11, 3);
            step = 2;
        } else if (gpu >= limits.warm || battery >= 425) {
            target = ceiling(14, 2);
        } else if (gpu >= limits.hot || battery >= 405) {
            target = ceiling(16, 1);
        } else if (gpu > -1000 && cpu > -1000 && battery > -1000 &&
                   gpu <= limits.cool && cpu < limits.cpuCool && battery < 395) {
            // Require two seconds of continuous cooling before gradual recovery.
            if (coolSamples_ < 4) ++coolSamples_;
            if (coolSamples_ >= 4 && current_ < high_) ++current_;
            return current_;
        }
        coolSamples_ = 0;
        // A hotter sample must never lift a stricter cap, even across profiles.
        if (current_ > target) current_ -= current_ - target < step ? current_ - target : step;
        return current_;
    }

    void resetCooling() { coolSamples_ = 0; }

private:
    uint32_t ceiling(uint32_t nominal, uint32_t drop) const {
        // Retain a derating step even at exactly L16/L14/L11. Saturate at
        // the configured minimum instead of falling straight to it on equality.
        const uint32_t cap = high_ > drop ? high_ - drop : low_;
        return clampLevel(nominal, low_, cap > low_ ? cap : low_);
    }
    const uint32_t low_, high_;
    uint32_t current_;
    uint32_t coolSamples_ = 0;
};

} // namespace iceland_gpu
#endif
