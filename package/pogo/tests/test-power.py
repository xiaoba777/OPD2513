#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host checks for the OPD2513 cover and dock power policy. No device I/O."""
import subprocess, tempfile
from pathlib import Path
script=Path(__file__).resolve()
pkg=script.parents[2]
lamp=pkg
assert 'beginLidSuspend(root);' in (pkg/'power/IcelandSleep.cpp').read_text()
src=r'''
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <functional>
#include <initializer_list>
#include "power/IcelandLid.h"
#include "pogo/PogoLamp.h"
using L=IcelandLid;
constexpr unsigned kTlmmPins=218, kTlmmStride=4096, kIntrEnable=1;
uint32_t regs[kTlmmPins*1024], gSavedCfg[kTlmmPins];
uintptr_t gTlmmVa=(uintptr_t)regs;
bool gTlmmPass=true, reject=false, masked=false;
int psci=0;
uint32_t route=3;
bool pinUsable(unsigned i) { return i<kTlmmPins && i!=36; }
uint32_t *pinIntrCfg(unsigned i) { assert(pinUsable(i)); return regs+1024*i+2; }
// Emulate TLMM level re-latch even when only summary forwarding is off.
// RAW_STATUS_EN and the selected level alone suffice to latch INTR_STATUS.
unsigned relatches=0, restoreGlitch=0;
void barrier(){
    const unsigned cfg=*pinIntrCfg(L::pin);
    unsigned *pin=regs+1024*L::pin;
    if (restoreGlitch && cfg==gSavedCfg[L::pin]) {
        --restoreGlitch;
        pin[3]|=1;
    }
    if ((cfg&0x1cu)==0x10u && !!(pin[1]&1)==!!(cfg&2u) && !(pin[3]&1)) {
        ++relatches;
        pin[3]|=1;
    }
}
int armcpu_sleep_psci_control(int,int) { return psci; }
int armcpu_spi_attach(unsigned id,bool edge,void (*)(void *),void *,uint32_t *flags,uint64_t *) {
    assert(id==240 && !edge); *flags=route; return reject?-1:0;
}
int armcpu_spi_mask(unsigned id,bool disable) { assert(id==240); masked=disable; return 0; }
bool iceland_lid_closed();
enum { WakeNone=0, WakePower=1, WakePogo=2, WakeLid=3 };
int gWakeSource=WakeNone;
constexpr auto kAppleClamshellCausesSleepKey="AppleClamshellCausesSleep";
constexpr auto kRootDomainSleepReasonKey="Last Sleep Reason";
constexpr auto kIOPMClamshellSleepKey="Clamshell Sleep";
constexpr unsigned kIOPMClamshellOpened=1024, kIOPMClamshellClosed=16, kIOPMEnableClamshell=128;
constexpr bool kOSBooleanFalse=false;
struct OSString {
    const char *title;
    bool isEqualTo(const char *s) { return !strcmp(s,title); }
};
using OSObject=OSString;
#define OSDynamicCast(T,o) static_cast<T *>(o)
#define OSSafeReleaseNULL(o) do { (o)=nullptr; } while(0)
uint64_t nowMs;
uint64_t sleepNowMs() { return nowMs; }
bool iceland_buttons_irq_ready() { return true; }
void iceland_sleep_exit_dark_charge(const char *) {}
unsigned iceland_pogo_power_status() { return 0; }
struct IOPMrootDomain {
    unsigned closed=0, requests=0, enables=0, active=0, tickles=0, samples=0, flags=0;
    bool powerd=false, external=false, sleep=true;
    OSString reason{"Software Sleep"};
    OSObject *copyProperty(const char *s) { assert(!strcmp(s,kRootDomainSleepReasonKey)); return &reason; }
    bool getProperty(const char *s) { assert(!strcmp(s,kAppleClamshellCausesSleepKey)); return sleep; }
    void setProperty(const char *s,unsigned v,unsigned) { if (!strcmp(s,"OPDLidStatus")) flags=v; }
    void requestUserActive(IOPMrootDomain *, const char *) { ++active; }
    void receivePowerNotification(unsigned msg) {
        if (msg==kIOPMEnableClamshell) ++enables;
        else if (msg==kIOPMClamshellOpened) ++samples;
        else if (msg==(kIOPMClamshellOpened|65536u)) ++tickles;
        else { assert(msg==kIOPMClamshellClosed); ++closed; if (!powerd && !external) ++requests; }
        sleep=!powerd && !external;
    }
} pm;
struct IOService { static IOPMrootDomain *getPMRootDomain(){return &pm;} };
struct Done {};
std::function<void()> onPoll;
void IOSleep(unsigned ms) {
    nowMs+=ms;
    assert(nowMs<120000);
    onPoll();
}
'''
src+=(pkg/'power/IcelandLid.inc').read_text()
src+=r'''
bool iceland_lid_closed() { return lidState==L::Closed; }
void openedAfterSleep(bool tail) {
    lidArm();
    assert(lidArmed && lidWasClosed);
    *lidReg(4)=1; *lidReg(12)=1;
    assert(lidWakeEdge());
    gWakeSource=WakeLid;
    lidLastWake=(++lidEntries<<8)|19u;
    lidDisarm();
    assert(lidRestoreStatus==3 && !*lidReg(12));
    lidResume=1;
    if (tail) lidUnexpected(nullptr);
    assert(!masked && lidHealthy());
    processBoardResume(&pm);
    lidSuspending=0;
}
void resetBoard() {
    pm={}; masked=false; gWakeSource=WakeNone;
    lidEntries=1; lidLastWake=273;
    nowMs=lidState=lidFault=lidSuspending=lidResume=lidReject=lidTail=lidTailCount=0;
    *lidReg(4)=1; *lidReg(8)=gSavedCfg[L::pin]; *lidReg(12)=0;
}
void delayedIRQTest(bool late) {
    resetBoard();
    unsigned stage=0;
    uint64_t opened=0;
    onPoll=[&]{
        if (!stage && lidState==L::Open) {
            *lidReg(4)=0; stage=1;
        } else if (stage==1 && pm.closed) {
            beginLidSuspend(&pm); openedAfterSleep(false);
            opened=nowMs; stage=2;
        } else if (stage==2 && nowMs-opened >= (late ? 500u : 100u)) {
            assert(bool(lidTail)==!late);
            lidUnexpected(nullptr);
            assert(lidHealthy()==!late && masked==late);
            assert(lidTailCount==unsigned(!late));
            assert(lidUnexpectedFlags==(late ? 14u : 15u));
            throw Done{};
        }
    };
    try { lidWorker(); assert(false); } catch (Done&) {}
    onPoll=nullptr;
}
void workerTest(bool early, bool cancelled, bool block, bool external, bool tail, bool immediate) {
    resetBoard();
    int phase=0;
    uint64_t resumed=0;
    onPoll=[&]{
        if (!phase && lidState==L::Open) {
            assert(pm.enables==1 && pm.samples==1 && !pm.tickles);
            *lidReg(4)=0; phase=1;
        } else if (phase==1 && pm.closed) {
            assert(pm.requests==1 && lidState==L::Closed);
            pm.reason.title=kIOPMClamshellSleepKey;
            beginLidSuspend(&pm);
            if (early) *lidReg(4)=1;
            phase=2;
        } else if (phase==2) {
            if (early && lidState!=L::Open) return;
            if (early) assert(pm.tickles==1 && pm.active==1 && nowMs<1000);
            if (!early && nowMs<30000) return;
            if (cancelled) {
                assert(early); lidSuspending=0;
            } else {
                pm.powerd=true;
                openedAfterSleep(tail);
                assert(lidLastWake==531 && lidTailCount==unsigned(tail));
                assert(!pm.sleep && !iceland_lid_closed());
            }
            pm.powerd=block; pm.external=external;
            if (block || external) pm.sleep=false;
            resumed=nowMs;
            phase=3;
        } else if (phase==3 && nowMs-resumed>(immediate ? 100u : 7000u)) {
            assert((immediate || !lidTail) && pm.enables==1 && pm.flags==117);
            if (!immediate) assert(pm.sleep==(!block && !external));
            assert(pm.samples==((!immediate && (!cancelled || block || external))?2u:1u));
            assert(pm.tickles==1u+unsigned(early && !cancelled) && pm.active==pm.tickles);
            *lidReg(4)=0; phase=4;
        } else if (phase==4 && pm.closed==2) {
            assert(pm.flags==122 && iceland_lid_closed());
            assert(pm.requests==((block || external)?1u:2u));
            if (!block && !external) {
                beginLidSuspend(&pm); openedAfterSleep(true);
                assert(!iceland_lid_closed() && !masked);
            }
            throw Done{};
        }
    };
    try { lidWorker(); assert(false); } catch (Done&) {}
    onPoll=nullptr;
}
int main() {
    PogoResume hello;
    hello.start(10);
    assert(!hello.request(24,1,false,true) && !hello.request(25,1,false,false));
    assert(hello.request(26,2,false,true));
    assert(!hello.request(176,3,false,true) && !hello.waiting);
    hello.start(200);
    for(unsigned i=0;i<3;i++) assert(hello.request(215+150*i,3,false,true));
    assert(!hello.request(700,3,false,true) && !hello.request(760,3,false,true));
    hello.start(800);
    assert(!hello.request(900,3,true,true) && !hello.request(920,3,false,true));
    puts("PASS dock resume, reply, retry budget, busy bus and interrupted handshake");

    assert(L::input(0) && L::input(0x1800) && !L::input(0x800));
    assert(!L::input(0x200) && !L::input(4) && !L::input(~0u));
    for (unsigned i=0;i<65536;i++) {
        for (bool closed:{false,true}) {
            auto v=L::config(i,closed);
            assert((v&~L::owned)==(i&~L::owned));
            assert((v&L::owned)==(closed?0x312u:0x31eu));
        }
    }
    L lid;
    for(unsigned i=0;i<10000;++i) assert(!lid.observe(i,L::Closed,true));
    assert(!lid.observe(10000,L::Open,true));
    assert(lid.observe(10030,L::Open,true)==L::Open);
    assert(!lid.observe(10100,L::Closed,true));
    assert(!lid.observe(10189,L::Closed,true));
    assert(!lid.observe(10190,L::Open,true));
    assert(!lid.observe(10200,L::Closed,true));
    assert(!lid.observe(10299,L::Closed,false));
    assert(!lid.observe(10300,L::Closed,true));
    assert(lid.observe(10390,L::Closed,true)==L::Closed);
    assert(!lid.observe(10400,L::Open,true));
    assert(lid.observe(10430,L::Open,true)==L::Open);
    constexpr unsigned old=0x742;
    *lidReg(0)=0x1800; *lidReg(4)=1;
    *lidReg(8)=gSavedCfg[L::pin]=old;
    regs[36*1024+2]=0x301;
    *pinIntrCfg(20)=0x301; assert(!lidAttach()); *pinIntrCfg(20)=0;
    *lidReg(8)=old|128; assert(!lidAttach()); *lidReg(8)=old;
    psci=1; assert(!lidAttach()); psci=0;
    reject=true; assert(!lidAttach()); reject=false;
    assert(lidAttach() && *lidReg(8)==old);
    lidAttached=true;
    lidArm(); assert(!lidArmed);
    for(int i=0;i<1000;++i) {
        lidState=L::Open;
        lidArm(); assert(lidArmed && !lidWasClosed && (*lidReg(8)&L::owned)==0x31f);
        *lidReg(12)=1; assert(!lidWakeEdge());
        *lidReg(4)=0; *lidReg(12)=1; assert(!lidWakeEdge());
        *lidReg(4)=1; *lidReg(12)=1; assert(lidWakeEdge());
        lidDisarm(); assert(!lidArmed && *lidReg(8)==old);
        lidState=L::Closed; *lidReg(4)=0;
        lidArm(); assert(lidArmed && lidWasClosed && (*lidReg(8)&L::owned)==0x313);
        *lidReg(12)=1; assert(!lidWakeEdge());
        *lidReg(4)=1; *lidReg(12)=1; assert(lidWakeEdge());
        lidDisarm(); assert(!lidArmed && *lidReg(8)==old && *lidReg(12)==0);
        lidArm(); assert(lidWasClosed); // reopened during the suspend handoff
        *lidReg(12)=1; assert(lidWakeEdge()); lidDisarm();
    }
    assert(relatches>=1000);
    puts("PASS active-high TLMM re-latch model and raw status masking");
    lidUnexpected(nullptr); assert(masked && !lidHealthy()); lidArm(); assert(!lidArmed);
    for (bool tail:{false,true}) for (bool early:{false,true})
    for (bool cancelled:{false,true}) for (bool block:{false,true}) for (bool external:{false,true}) {
        if (cancelled && !early) continue;
        for (bool immediate:{false,true}) workerTest(early,cancelled,block,external,tail,immediate);
    }
    resetBoard();
    for(unsigned i=0;i<1000;++i) {
        lidState=L::Closed; *lidReg(4)=0; beginLidSuspend(&pm);
        openedAfterSleep(true);
        assert(lidState==L::Open && !lidTail && lidTailCount==i+1 && !masked);
    }
    lidUnexpected(nullptr); assert(masked && lidFault==1);
    for(unsigned i=0;i<4;++i) {
        resetBoard(); lidState=L::Closed; beginLidSuspend(&pm); openedAfterSleep(false);
        assert(lidTail);
        if (i==0) *lidReg(12)=1;          // still asserted
        if (i==1) *lidReg(8)=old|1;       // GPIO IRQ enabled
        if (i==2) lidFault=2;             // restore fault
        if (i==3) { gWakeSource=WakePower; lidArm(); assert(!lidTail); lidDisarm(); assert(!lidTail); }
        lidUnexpected(nullptr);
        assert(masked && !lidHealthy() && lidFault==(i==2 ? 2u : 1u));
    }
    resetBoard();
    lidState=L::Open; pm.reason.title=kIOPMClamshellSleepKey;
    beginLidSuspend(&pm); openedAfterSleep(true); // opened before SystemWillSleep callback
    pm.reason.title="Software Sleep"; beginLidSuspend(&pm); lidArm();
    assert(lidArmed && !lidWasClosed && !lidTail); // manual sleep must not wake with an open lid
    delayedIRQTest(false); delayedIRQTest(true);
    for (unsigned glitch:{1u,2u}) {
        resetBoard();
        lidState=L::Closed; *lidReg(4)=0; beginLidSuspend(&pm);
        lidArm(); assert(lidArmed);
        *lidReg(4)=1; *lidReg(12)=1;
        assert(lidWakeEdge()); gWakeSource=WakeLid;
        restoreGlitch=glitch;
        lidDisarm();
        assert(!restoreGlitch && *lidReg(8)==old);
        assert(lidRestoreStatus==(glitch==1u ? 11u : 27u));
        lidUnexpected(nullptr);
        assert(masked==(glitch==2u) && lidHealthy()==(glitch==1u));
    }
    puts("PASS delayed and expired IRQ, one restore re-latch, stuck-source isolation");
    puts("PASS 1000 single pending IRQs, 48 worker tests incl. rapid reopen, immediate/delayed second close, vetoes, manual sleep and fault containment.");
    for(unsigned saved:{0,25,50,75,100}) {
        PogoLamp lamp;
        lamp.update(1,0,false,saved,0,0,0);
        assert(!lamp.ready(300,0,true) && lamp.ready(301,0,true));
        lamp.record(301,0,true);
        lamp.update(302,1,true,saved,0,0,0);
        assert(lamp.level==0 && lamp.ready(302,1,true) && !lamp.ready(302,1,false));
        lamp.record(302,1,false);
        assert(!lamp.ready(325,2,true) && lamp.ready(326,2,true));
        lamp.record(326,2,false);
        lamp.record(350,2,false); assert(!lamp.ready(400,2,true));
        lamp.update(401,2,true,saved,0,0,3); assert(lamp.level==0);
        lamp.update(410,2,false,saved,0,0,3);
        assert(lamp.level==saved && lamp.ready(460,4,true));
        lamp.record(460,4,true); assert(!lamp.ready(1000,5,true));
    }
    puts("PASS 1000 cover cycles incl. manual sleep, handoff and restore, pin ownership, debounce, 5 lamp levels and stale replies.");
}
'''
with tempfile.TemporaryDirectory() as d:
    exe=Path(d)/'policy'
    subprocess.run(['clang++','-std=c++17','-Wall','-Wextra','-Werror','-Wno-pointer-bool-conversion',
      '-Wno-unused-variable','-fsanitize=address,undefined','-fno-sanitize-recover=all','-O1',
      '-I',pkg,'-I',lamp,'-x','c++','-','-o',exe],input=src,text=True,check=True)
    subprocess.run([exe],check=True)
