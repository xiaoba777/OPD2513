// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "../package/adreno840/IcelandGpuGovernor.h"
#include <cassert>
#include <cstdio>
#include <initializer_list>

using namespace iceland_gpu;

static uint32_t steady(uint32_t low, uint32_t high, int gpu, int cpu, int battery,
                       ThermalLimits limits) {
    ThermalCap cap(low, high);
    for (unsigned i = 0; i < 20; ++i) {
        const uint32_t previous = cap.level();
        const uint32_t value = cap.sample(gpu, cpu, battery, limits);
        assert(low <= value && value <= previous);
    }
    return cap.level();
}

static void thermalTests() {
    const auto balanced = limitsFor(1, false);
    assert(steady(1, 16, 600, 600, 404, balanced) == 16);
    assert(steady(1, 16, 600, 600, 405, balanced) == 15);
    assert(steady(1, 16, 600, 600, 424, balanced) == 15);
    assert(steady(1, 16, 600, 600, 425, balanced) == 14);
    assert(steady(1, 16, 600, 600, 445, balanced) == 11);
    assert(steady(1, 16, 600, 1030, 250, balanced) == 11);
    assert(steady(1, 16, 960, 600, 250, balanced) == 14);
    assert(steady(1, 16, 1020, 600, 250, balanced) == 11);
    assert(steady(1, 18, 600, 600, 405, balanced) == 16);
    assert(limitsFor(3, false).hot == limitsFor(2, false).hot);
    assert(limitsFor(3, false).hot < limitsFor(3, true).hot);

    unsigned cases = 0;
    for (uint32_t hi = 1; hi <= 18; ++hi) {
        for (uint32_t lo = 1; lo <= hi; ++lo) {
            for (unsigned mode = 0; mode < 4; ++mode) {
                for (bool manual : {false, true}) {
                    const auto limits = limitsFor(mode, manual);
                    uint32_t previous = hi;
                    for (int t = 380; t <= 460; ++t) {
                        const uint32_t cap = steady(lo, hi, 600, 600, t, limits);
                        assert(cap <= previous);
                        previous = cap;
                        ++cases;
                    }
                    previous = hi;
                    for (int t = 800; t <= 1050; ++t) {
                        const uint32_t cap = steady(lo, hi, t, 600, 250, limits);
                        assert(cap <= previous);
                        previous = cap;
                        ++cases;
                    }
                }
            }
        }
    }
    std::printf("Thermal sweeps: %u combinations passed\n", cases);

    // Emergency -> warm -> hot must not raise the cap. Sensor dropout,
    // hysteresis-band samples and sleep interrupt recovery.
    ThermalCap cap(1, 16);
    auto step = [&](int t) { return cap.sample(600, 600, t, balanced); };
    assert(step(445) == 14 && step(445) == 12 && step(445) == 11);
    for (int t : {425, 405, 400, 390, 390, 390, 395, 390, 390, 390, -1000})
        assert(step(t) == 11);
    for (int i = 0; i < 3; ++i) assert(step(390) == 11);
    cap.resetCooling();
    for (int i = 0; i < 3; ++i) assert(step(390) == 11);
    assert(step(390) == 12);
    for (int i = 0; i < 10; ++i) step(390);
    assert(cap.level() == 16);
}

static void displayTests() {
    assert(refreshRate(0, 90) == 90 && refreshRate(75, 0) == 120);
    assert(pollMs(1, true, 144, true) == 44);
    assert(pollMs(1, false, 144, false) == 10);
    assert(pollMs(0, false, 60, true) == 16);
    assert(pollMs(0, false, 90, true) == 11);
    assert(pollMs(1, false, 120, true) == 8);
    assert(pollMs(1, false, 144, true) == 6);
    IcelandGpuDisplayFeedback feedback = {};
    IcelandGpuGovernor gov;
    uint64_t now = 5000000000ULL;
    for (uint32_t hz : {60u, 90u, 120u, 144u}) {
        assert(refreshRate(hz, 0) == hz);
        const auto frame = [&](uint32_t periods, uint32_t wait) {
            now += periods * 1000000u / hz;
            feedback.publish(now, wait);
            assert(gov.display(feedback.read(), now, hz));
            assert(!gov.display(feedback.read(), now, hz)); // don't replay the same flip
        };
        frame(1, 0);
        assert(!gov.interactive());
        frame(1, 0);
        frame(1, 0);
        assert(gov.interactive());
        frame(2, 0);
        assert(!gov.interactive());
        assert(gov.window(now, 600000, 300) == 240000);
        frame(1, 5000); // exceeds half a frame only for 120/144 Hz
        assert(gov.window(now, 600000, 300) == (hz >= 120 ? 750000u : 240000u));
        frame(1, 99000);
        assert((feedback.read() & 65535u) == 65535u);
        gov.reset(feedback.read(), hz);
        assert(!gov.display(feedback.read(), now, hz));
        assert(!gov.presenting(now));
    }
    feedback.publish(now + 1, 0);
    assert(!gov.display(feedback.read(), now, 144));
    assert(gov.display(feedback.read(), now + 1, 144));
    now += 100000;
    assert(!gov.presenting(now));
    assert(gov.window(now, 600000, 300) == 400000); // compute-only load
    assert(gov.window(now, 600000, 950) == 1200000);
    gov.pause();
    assert(gov.window(now, 160000, 100) == IcelandGpuGovernor::ResumeKhz);
    assert(gov.window(now, 160000, 100) < IcelandGpuGovernor::ResumeKhz);
    std::puts("Panel cadence, fence waits, idle, compute and resume passed");
}

int main() {
    thermalTests();
    displayTests();
    return 0;
}
