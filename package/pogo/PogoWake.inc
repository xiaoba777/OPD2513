// SPDX-License-Identifier: BSD-2-Clause-Patent
// QUP3 SE4 is already initialized and owned by the polled keyboard worker.
// ArmCpu snapshots enabled SPIs *before* sleepPrepare. Leave SPI 618 enabled
// during polling, with M/S gated at the UART. Touch neither DMA gate.
constexpr uint32_t kWakeMaster=0x614, kWakeSecondary=0x644, kWakeGate=0xe1c;
constexpr uint32_t kWakeMS=12u, kWakeLast=1u<<27, kWakeSecondaryFlag=1u<<31;
// Linux qcom_geni_serial_start_rx_fifo: service both long bursts and short tails.
// The attached UART already sets RX_WATERMARK=2 words. Never retune the port.
constexpr uint32_t kWakeRxIrqs=kWakeLast|(1u<<26);
enum class WakePhase { Before, Interrupt, Restore };
static struct {
    uint32_t before, irqs, bytes, status, errors, late;
    PogoWakeFilter::Reports reports;
} wakeStats; // boot core writes while quiesced; dock worker reads after resume
static uintptr_t wakeRx;
static uint32_t wakeOriginalMS, wakeState, wakeHeld, wakeResume;
static uint64_t wakeTailDeadline;
static uint64_t wakeLastInput[3]; // worker only, one timestamp per report family
static struct {
    uintptr_t base;
    uint32_t master, secondary;
    PogoWakeFilter filter;
} sleepingRx;

// pogoWakeStatus: 0 ready, 1 fault, 2 valid SPI registration, 3 published.
// Last sleep: 4 armed, 5 received bytes, 6 accepted input. Session details:
// 7 stray IRQ, 8 FIFO fault, 9 gate/config error, 10 stray retry used,
// 11 SPI request failed, 12 permanent bad GIC readback (no detach API).
enum : uint32_t {
    kWakeReady=1u, kWakeFault=2u, kWakeRegistered=4u, kWakePublished=8u,
    kWakeArmed=16u, kWakeBytes=32u, kWakeAccepted=64u, kWakeStray=128u,
    kWakeFifoError=256u, kWakeConfigError=512u, kWakeRetried=1024u,
    kWakeSpiError=2048u, kWakeBadRoute=4096u,
    kWakeTailSeen=1u<<13, kWakeTailFault=1u<<14, // last wake tail, sticky duplicate/late
};
uint32_t pogoWakeStatus() {
    uint32_t state=__atomic_load_n(&wakeState,__ATOMIC_ACQUIRE);
    if (__atomic_load_n(&wakeRx,__ATOMIC_ACQUIRE)) {
        state |= kWakePublished;
        if ((state & (kWakeRegistered|kWakeFault)) == kWakeRegistered) state |= kWakeReady;
    }
    return state;
}

void wakeMark(uint32_t flags) {
    __atomic_fetch_or(&wakeState,flags,__ATOMIC_RELEASE);
}

// Use ArmCpu's architectural counter. No kernel clock, timers or UART MMIO
// in the runtime IRQ. A zero frequency disallows the exception.
static uint64_t wakeTailNow() {
#ifdef KERNEL
    uint64_t ticks;
    __asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(ticks));
    return ticks;
#else
    return nowMs(); // host GENI model
#endif
}
static uint64_t wakeTailWindow() {
#ifdef KERNEL
    uint64_t hz;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));
    return hz/4u;
#else
    return 250u;
#endif
}

// ArmCpu accepted the pending 618 via HPPIR without IAR/EOI. Permit exactly
// one delayed EOI after a verified pogo wake. A duplicate or expired token
// quarantines the source until detach, even if the worker has a retry left.
void strayRxIrq(void *) {
    const uint64_t until=__atomic_exchange_n(&wakeTailDeadline,0ull,__ATOMIC_ACQ_REL);
    const uint32_t state=pogoWakeStatus();
    if (until && (state&kWakeReady) && wakeTailNow()<until) {
        wakeMark(kWakeTailSeen);
        return;
    }
    if (armcpu_spi_mask) (void)armcpu_spi_mask(kPogoWakeIntid,true);
    const bool invalid=until || (state&kWakeTailSeen);
    wakeMark(kWakeFault|kWakeStray|(invalid ? kWakeTailFault : 0u));
}

bool wakeUartReady(uintptr_t base) {
    return (rd32(base,kGeniStatus)&0x1001u)==0x1000u && // RX active, TX idle
           !(rd32(base,kGeniTxFifoSt)&0x0fffffffu) &&
           !(rd32(base,kGeniDmaMode)&1u) && !rd32(base,kGeniLoopback);
}

bool setWakeGate(uintptr_t base, uint32_t ms) {
    const uint32_t gate=rd32(base,kWakeGate);
    const uint32_t next=(gate&~kWakeMS) | (ms&kWakeMS);
    if (gate!=next) wr32(base,kWakeGate,next);
    if (rd32(base,kWakeGate)==next) return true;
    wakeMark(kWakeFault|kWakeConfigError);
    return false;
}

void publishRxForSleep(uintptr_t base) {
    unsigned requested=0;
    if (!base || !PE_parse_boot_argn("pogo-w",&requested,sizeof(requested)) || requested!=1 ||
        !armcpu_spi_attach || !armcpu_spi_mask ||
        (pogoWakeStatus() & (kWakePublished|kWakeBadRoute))) return;
    __atomic_fetch_and(&wakeState,kWakeRegistered,__ATOMIC_ACQ_REL);
    if (!wakeUartReady(base)) {
        wakeMark(kWakeFault|kWakeConfigError);
        return;
    }
    // The ROM may have left M/S enabled even on a polled port. Do not
    // change IRQ enables or acknowledge anything before exclusive attach.
    wakeOriginalMS=rd32(base,kWakeGate)&kWakeMS;
    if (!setWakeGate(base,0)) {
        (void)setWakeGate(base,wakeOriginalMS);
        return;
    }
    if (!(pogoWakeStatus()&kWakeRegistered)) {
        uint32_t flags=0;
        const int rc=armcpu_spi_attach(kPogoWakeIntid,false,strayRxIrq,nullptr,&flags,nullptr);
        iceland_power_log("iceland-pogo: wake attach intid=%u rc=%x flags=%x ms=%x\n",
                          kPogoWakeIntid,rc,flags,wakeOriginalMS);
        if (rc) {
            wakeMark(kWakeFault|kWakeSpiError);
            (void)setWakeGate(base,wakeOriginalMS);
            return; // no ownership, never mask another handler's line
        }
        // ArmCpu readback: group 1, enabled, level, priority in bits 8..15.
        if ((flags&7u)!=3u) {
            wakeMark(kWakeFault|kWakeSpiError|kWakeBadRoute);
            if (!armcpu_spi_mask(kPogoWakeIntid,true)) (void)setWakeGate(base,wakeOriginalMS);
            return;
        }
        wakeMark(kWakeRegistered);
    } else if (armcpu_spi_mask(kPogoWakeIntid,false)) {
        wakeMark(kWakeFault|kWakeSpiError);
        (void)setWakeGate(base,wakeOriginalMS);
        return;
    }
    __atomic_store_n(&wakeRx,base,__ATOMIC_RELEASE);
}

void unpublishRxForSleep() {
    __atomic_store_n(&wakeTailDeadline,0ull,__ATOMIC_RELEASE);
    const uintptr_t base=__atomic_exchange_n(&wakeRx,uintptr_t(0),__ATOMIC_ACQ_REL);
    if (base) {
        if (armcpu_spi_mask(kPogoWakeIntid,true)) wakeMark(kWakeFault|kWakeSpiError);
        else (void)setWakeGate(base,wakeOriginalMS);
    }
    __atomic_store_n(&wakeHeld,0u,__ATOMIC_RELEASE);
    __atomic_store_n(&wakeResume,0u,__ATOMIC_RELEASE);
}

// Worker only. Retry one delayed runtime IRQ with the source isolated.
// Repeated strays, FIFO and readback faults stay quarantined until detach.
bool resumeWakeWorker() {
    const uint32_t state=__atomic_load_n(&wakeState,__ATOMIC_ACQUIRE);
    if ((state & (kWakeRegistered|kWakeFault|kWakeStray|kWakeRetried|kWakeFifoError|
                  kWakeConfigError|kWakeSpiError|kWakeTailFault)) == (kWakeRegistered|kWakeFault|kWakeStray)) {
        const uintptr_t base=__atomic_load_n(&wakeRx,__ATOMIC_ACQUIRE);
        if (base && wakeUartReady(base) && !(rd32(base,kWakeGate)&kWakeMS)) {
            wakeMark(kWakeRetried);
            __atomic_fetch_and(&wakeState,~kWakeFault,__ATOMIC_ACQ_REL);
            if (armcpu_spi_mask(kPogoWakeIntid,false)) wakeMark(kWakeFault|kWakeSpiError);
        }
    }
    if (!__atomic_load_n(&wakeResume,__ATOMIC_ACQUIRE)) return false;
    __atomic_store_n(&wakeResume,0u,__ATOMIC_RELEASE);
    const uint64_t now=nowMs();
    for (auto &last : wakeLastInput) last=now;
    return true;
}

// Called after CRC and address validation in the awake parser. Consume
// repeated reports for the held family through its first real release.
// Drop a lost release after 1600 ms of *silence* from this family (same
// timeout as mediaReport). Continuous repeats renew the quiet deadline.
bool suppressWakeReport(unsigned cmd, const uint8_t *payload, unsigned length) {
    if (cmd<1 || cmd>3) return false;
    const uint32_t mask=1u<<cmd;
    if (!(__atomic_load_n(&wakeHeld,__ATOMIC_ACQUIRE)&mask)) return false;
    const auto state=PogoWakeFilter::classify(payload,length,cmd);
    if (state==PogoWakeFilter::Ignore) return true;
    const uint64_t now=nowMs();
    uint64_t &last=wakeLastInput[cmd-1];
    if (state==PogoWakeFilter::Released ||
        (!__atomic_load_n(&wakeResume,__ATOMIC_ACQUIRE) && now-last>=1600u)) {
        __atomic_fetch_and(&wakeHeld,~mask,__ATOMIC_ACQ_REL);
        return state==PogoWakeFilter::Released;
    }
    last=now;
    return true;
}

// Boot core only, interrupts masked. A bounded drain also serves to drop
// pre-sleep input and absorb any release coalesced with the waking report.
bool consumeWakeRx(WakePhase phase=WakePhase::Interrupt) {
    const uintptr_t base=sleepingRx.base;
    if (!base || (pogoWakeStatus()&kWakeFault)) return false;
    const uint32_t irq=rd32(base,kGeniSIrqSt);
    // Acknowledge the snapshot before FIFO reads. A second LAST that arrives
    // while draining must stay pending, even if it uses the very same bit.
    if (irq) wr32(base,kGeniSIrqClr,irq);
    wr32(base,kGeniMIrqClr,kWakeSecondaryFlag);
    if (phase==WakePhase::Interrupt) { ++wakeStats.irqs; wakeStats.status |= irq; }
    const uint32_t fifo=rd32(base,kGeniRxFifoSt);
    unsigned words=fifo&0x01ffffffu;
    const uint32_t tail=(fifo&(1u<<31)) ? ((fifo>>28)&7u) : 0;
    if (words>256 || (words && tail>4)) {
        (void)setWakeGate(base,0);
        wakeMark(kWakeFault|kWakeFifoError);
        return false;
    }
    // Include line/overflow errors raised between the IRQ and FIFO snapshots.
    const uint32_t errors=(irq | rd32(base,kGeniSIrqSt)) & ((15u<<9)|(3u<<24));
    const bool corrupt=errors!=0;
    if (corrupt) sleepingRx.filter.sync=sleepingRx.filter.used=0;
    const uint32_t bytes=words*4u-(words && tail ? 4u-tail : 0u);
    if (phase==WakePhase::Before) wakeStats.before+=bytes;
    else if (phase==WakePhase::Restore) wakeStats.late+=bytes;
    else {
        if (words) wakeMark(kWakeBytes);
        wakeStats.bytes+=bytes;
        wakeStats.errors+=corrupt;
        wakeStats.status|=errors;
    }
    bool input=false;
    while (words) {
        --words;
        const uint32_t word=rd32(base,kGeniRxFifo);
        if (corrupt) continue;
        const unsigned count=(!words && tail) ? tail : 4;
        for (unsigned i=0;i<count;++i)
            if (sleepingRx.filter.byte(uint8_t(word>>(8*i)),crc16)) input=true;
    }
    if (input && phase==WakePhase::Interrupt) wakeMark(kWakeAccepted);
    return input;
}

void restoreWakeRx(bool fromPogo=false) {
    const uintptr_t base=sleepingRx.base;
    if (!base) return;
    const bool closed=setWakeGate(base,0);
    if (pogoWakeStatus()&kWakeArmed) {
        // Preserve the in-sleep report counts before swallowing a late release.
        wakeStats.reports=sleepingRx.filter.reports;
        if (closed) (void)consumeWakeRx(WakePhase::Restore);
        __atomic_store_n(&wakeHeld,sleepingRx.filter.held,__ATOMIC_RELEASE);
    }
    if (closed) {
        wr32(base,kWakeSecondary,sleepingRx.secondary);
        wr32(base,kWakeMaster,sleepingRx.master);
        if (rd32(base,kWakeSecondary)!=sleepingRx.secondary || rd32(base,kWakeMaster)!=sleepingRx.master)
            wakeMark(kWakeFault|kWakeConfigError);
    } else {
        // Do not restore broad enables behind a stuck-open gate.
        wr32(base,kWakeSecondary,0);
        wr32(base,kWakeMaster,0);
    }
    // Still on the boot core with interrupts masked. Never grant a tail for
    // a rejected/lid-blocked report or input first seen during restoration.
    constexpr uint32_t required=kWakeReady|kWakeArmed|kWakeAccepted;
    if (fromPogo && closed && (pogoWakeStatus()&required)==required &&
        wakeUartReady(base) && !(rd32(base,kWakeGate)&kWakeMS)) {
        const uint64_t duration=wakeTailWindow();
        if (duration) __atomic_store_n(&wakeTailDeadline,wakeTailNow()+duration,__ATOMIC_RELEASE);
    }
    sleepingRx={};
    __atomic_store_n(&wakeResume,1u,__ATOMIC_RELEASE);
}

void prepareWakeRx() {
    if (sleepingRx.base) return;
    wakeStats={};
    __atomic_store_n(&wakeTailDeadline,0ull,__ATOMIC_RELEASE);
    __atomic_fetch_and(&wakeState,~(kWakeArmed|kWakeBytes|kWakeAccepted|kWakeTailSeen),__ATOMIC_ACQ_REL);
    if (!(pogoWakeStatus()&kWakeReady)) return;
    const uintptr_t base=__atomic_load_n(&wakeRx,__ATOMIC_ACQUIRE);
    if (!base || !wakeUartReady(base) || (rd32(base,kWakeGate)&kWakeMS)) return;
    sleepingRx.base=base;
    sleepingRx.master=rd32(base,kWakeMaster);
    sleepingRx.secondary=rd32(base,kWakeSecondary);
    (void)consumeWakeRx(WakePhase::Before);
    __atomic_fetch_and(&wakeState,~(kWakeBytes|kWakeAccepted),__ATOMIC_ACQ_REL);
    sleepingRx.filter={};
    if (pogoWakeStatus()&kWakeFault) {
        sleepingRx={};
        return;
    }
    sleepingRx.filter.held=__atomic_load_n(&wakeHeld,__ATOMIC_ACQUIRE);
    wr32(base,kWakeMaster,kWakeSecondaryFlag);
    wr32(base,kWakeSecondary,kWakeRxIrqs);
    if (rd32(base,kWakeMaster)!=kWakeSecondaryFlag || rd32(base,kWakeSecondary)!=kWakeRxIrqs ||
        !setWakeGate(base,kWakeMS)) {
        wakeMark(kWakeFault|kWakeConfigError);
        restoreWakeRx();
        return;
    }
    wakeMark(kWakeArmed);
}
