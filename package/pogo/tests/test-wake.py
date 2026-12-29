#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the plus37 sleep-only pogo code against a host-side GENI/GIC model."""
from pathlib import Path
import subprocess
import tempfile

script = Path(__file__).resolve()
pogo = script.parents[1]
keyboard = (pogo / "IcelandPogoKeyboard.cpp").read_text()
source = r"""
#include <cassert>
#include <cstdio>
#include <cstring>
#include <deque>
#include <vector>
#include "PogoWake.h"
"""
source += keyboard[keyboard.index("constexpr uint32_t kGeniForceDef"):keyboard.index("constexpr uint32_t kSpmiCore")]
protocol = (pogo / "PogoProtocol.h").read_text()
crc_start = protocol.index("uint16_t crc16(")
source += protocol[crc_start:protocol.index("\n}\n", crc_start)+3]
source += r"""
using Bytes=std::vector<uint8_t>;
constexpr uintptr_t uart=1;
constexpr uint32_t bootGates=0x4f, master=0xe0000021, secondary=0x04100200;
struct Model {
    uint32_t regs[1024]={}, tail=0, flags=0xa003, blocked=0, badFifo=0;
    std::deque<uint32_t> fifo;
    void (*handler)(void*)=nullptr;
    void (*afterLastPop)()=nullptr;
    unsigned attachCalls=0, maskCalls=0, writes=0, openings=0, request=1;
    bool enabled=false, reject=false, unmaskFail=false, inRuntimeIRQ=false;
} hw;

uint32_t rd32(uintptr_t base,uint32_t off) {
    assert(!hw.inRuntimeIRQ && base==uart);
    if (off==kGeniRxFifoSt) {
        if (hw.badFifo) return hw.badFifo;
        return uint32_t(hw.fifo.size()) | (hw.fifo.empty() ? 0 : 0x80000000u | (hw.tail<<28));
    }
    if (off==kGeniRxFifo) {
        assert(!hw.fifo.empty());
        auto word=hw.fifo.front();
        hw.fifo.pop_front();
        if (hw.fifo.empty() && hw.afterLastPop) {
            auto fn=hw.afterLastPop;
            hw.afterLastPop=nullptr;
            fn();
        }
        return word;
    }
    return hw.regs[off/4];
}
void wr32(uintptr_t base,uint32_t off,uint32_t value) {
    assert(!hw.inRuntimeIRQ && base==uart);
    ++hw.writes;
    if (off==hw.blocked) return;
    if (off==kGeniSIrqClr) hw.regs[kGeniSIrqSt/4]&=~value;
    if (off==kGeniMIrqClr) hw.regs[kGeniMIrqSt/4]&=~value;
    if (off==0xe1c) {
        assert((value&~12u)==(hw.regs[off/4]&~12u));
        if ((value&12u) && hw.enabled) {
            assert(rd32(base,0x614)==(1u<<31) && rd32(base,0x644)==((1u<<27)|(1u<<26)));
            ++hw.openings;
        }
    }
    hw.regs[off/4]=value;
}
void iceland_power_log(const char*,...) {}
uint64_t tick=0;
uint64_t nowMs() { return tick; }
bool PE_parse_boot_argn(const char* name,unsigned* value,unsigned) {
    assert(!strcmp(name,"pogo-w"));
    *value=hw.request;
    return true;
}
int attach(uint32_t id,bool edge,void(*handler)(void*),void*,uint32_t *flags,uint64_t*) {
    assert(id==618 && !edge && !(rd32(uart,0xe1c)&12u));
    ++hw.attachCalls;
    if (hw.reject) return -1;
    assert(!hw.handler);
    hw.handler=handler;
    *flags=hw.flags;
    hw.enabled=(*flags&2)!=0;
    return 0;
}
int mask(uint32_t id,bool disable) {
    assert(id==618 && hw.handler);
    ++hw.maskCalls;
    if (!disable && hw.unmaskFail) return -1;
    hw.enabled=!disable;
    return 0;
}
auto armcpu_spi_attach=attach;
auto armcpu_spi_mask=mask;
#include "PogoWake.inc"

void reset(uint32_t gate=bootGates) {
    hw=Model{};
    wakeRx=wakeOriginalMS=wakeState=wakeHeld=wakeResume=0;
    wakeTailDeadline=0;
    sleepingRx={};
    hw.regs[kGeniStatus/4]=1u<<12;
    hw.regs[kWakeGate/4]=gate;
    hw.regs[kWakeMaster/4]=master;
    hw.regs[kWakeSecondary/4]=secondary;
}
void polled(uint32_t gate=bootGates&~12u) {
    assert(rd32(uart,kWakeGate)==gate && rd32(uart,kWakeMaster)==master &&
           rd32(uart,kWakeSecondary)==secondary && !sleepingRx.base);
}
void arm() {
    assert(hw.enabled && (pogoWakeStatus()&15)==13); // ArmCpu snapshots GIC before prepare
    prepareWakeRx();
    assert(hw.enabled && sleepingRx.base==uart && (pogoWakeStatus()&kWakeArmed));
}
Bytes packet(uint8_t cmd,Bytes payload,uint8_t from=0xa1,uint8_t to=0xa2,uint8_t start=0xf1) {
    Bytes bytes(8,0x55);
    bytes.insert(bytes.end(),{start,from,to,cmd,uint8_t(payload.size())});
    bytes.insert(bytes.end(),payload.begin(),payload.end());
    const uint16_t crc=crc16(bytes.data()+8,5+payload.size());
    bytes.insert(bytes.end(),{uint8_t(crc>>8),uint8_t(crc),0xfe,0xaa,0xaa});
    return bytes;
}
Bytes join(Bytes a,const Bytes& b) {
    a.insert(a.end(),b.begin(),b.end());
    return a;
}
void queue(const Bytes& bytes) {
    assert(hw.fifo.empty() && !bytes.empty());
    hw.tail=bytes.size()%4;
    for (unsigned i=0;i<bytes.size();i+=4) {
        uint32_t word=0;
        for (unsigned j=0;j<4;++j) {
            const uint8_t b=i+j<bytes.size()?bytes[i+j]:0x99; // poison unused tail
            word|=uint32_t(b)<<(8*j);
        }
        hw.fifo.push_back(word);
    }
    hw.regs[kGeniSIrqSt/4]|=kWakeLast;
    hw.regs[kGeniMIrqSt/4]|=kWakeSecondaryFlag;
}
bool inject(const Bytes& bytes) {
    queue(bytes);
    const bool accepted=consumeWakeRx();
    assert(hw.fifo.empty() && !rd32(uart,kGeniSIrqSt) && !rd32(uart,kGeniMIrqSt));
    return accepted;
}
const Bytes key={0,0,5,0,0,0,0,0}, release(8,0), keyDown=packet(1,key), keyUp=packet(1,release);
const Bytes heartbeat=packet(0x2f,{5,2,0,0,0,0,0,0,0,0});

void ownership() {
    for (auto off:{kGeniStatus,kGeniTxFifoSt,kGeniDmaMode,kGeniLoopback}) {
        reset();
        hw.regs[off/4]|=1;
        publishRxForSleep(uart);
        assert(!hw.writes && !hw.attachCalls && !(pogoWakeStatus()&1));
    }
    reset(); hw.request=0; publishRxForSleep(uart);
    assert(!hw.writes && !hw.attachCalls);
    reset(); hw.regs[kGeniStatus/4]=0; publishRxForSleep(uart);
    assert(!hw.writes && !hw.attachCalls);
    reset(); hw.reject=true; publishRxForSleep(uart);
    assert(hw.attachCalls==1 && !hw.maskCalls && (pogoWakeStatus()&3)==2);
    polled(bootGates);
    for (auto flags:{0xa001u,0xa002u,0xa007u}) {
        reset(); hw.flags=flags;
        publishRxForSleep(uart); publishRxForSleep(uart);
        assert(hw.attachCalls==1 && !hw.enabled && (pogoWakeStatus()&3)==2);
        polled(bootGates);
    }
    reset(); hw.blocked=kWakeGate; publishRxForSleep(uart);
    assert(!hw.attachCalls && (pogoWakeStatus()&kWakeConfigError));
    polled(bootGates);
    for (auto gate:{0x40u,0x41u,0x46u,0x49u,bootGates}) {
        reset(gate); publishRxForSleep(uart); publishRxForSleep(uart);
        polled(gate&~12u);
        arm(); restoreWakeRx(); polled(gate&~12u);
        unpublishRxForSleep();
        assert(!hw.enabled && !(pogoWakeStatus()&9));
        polled(gate);
        publishRxForSleep(uart); arm(); restoreWakeRx();
        assert(hw.attachCalls==1);
        unpublishRxForSleep();
        hw.unmaskFail=true; publishRxForSleep(uart);
        assert(!hw.enabled && !(pogoWakeStatus()&1));
        polled(gate);
    }
}

void reports() {
    reset(); publishRxForSleep(uart);
    queue(keyDown); arm();
    assert(hw.fifo.empty() && !consumeWakeRx() && !(pogoWakeStatus()&kWakeAccepted));
    for (unsigned i=0;i<5000;++i) {
        assert(!inject(heartbeat));
        if (i==2499) {
            assert(inject(join(heartbeat,keyDown)));
            queue(keyUp);
            restoreWakeRx();
            assert(!wakeHeld && resumeWakeWorker() && !resumeWakeWorker());
            assert((pogoWakeStatus()&0x70)==0x70 && hw.enabled);
            polled(); arm();
        }
    }
    assert(!inject(keyUp));
    assert(!inject(packet(1,{0,0,1,1,1,1,1,1})));
    assert(!inject(packet(1,{0,0,4})));
    assert(!inject(packet(1,key,0xa2)) && !inject(packet(1,key,0xa1,0xa1)));
    assert(!inject(packet(2,{0,0,0,0,1})));
    assert(!inject(packet(0x3a,{2,1,0})) && !inject(packet(0x3b,{0x1c,2,0,1})));
    assert(!inject(packet(3,{0,0})) && !inject(packet(3,{3,25,0,10,0,2,0})));
    assert(!inject(packet(3,{3,25,0,10,0,3,18,0,2,0,2,1}))); // duplicate with button
    assert(!inject(packet(3,{3,25,0,10,0,19,8,11,0,0,2,0}))); // bad second point
    assert(!inject(packet(3,{0xa3,0,0,0,0,1,1})));
    auto corrupt=keyDown; corrupt[corrupt.size()-5]^=1;
    assert(!inject(corrupt)); corrupt=keyDown; corrupt.back()=0;
    assert(!inject(corrupt)); hw.regs[kGeniSIrqSt/4]=1u<<10;
    assert(!inject(keyDown));
    for (unsigned len=0;len<=255;++len) assert(!inject(packet(0x2f,Bytes(len,0x12))));
    for (unsigned cut=1;cut<keyDown.size();++cut) {
        assert(!inject(Bytes(keyDown.begin(),keyDown.begin()+cut)));
        assert(inject(Bytes(keyDown.begin()+cut,keyDown.end())));
        assert(!inject(keyUp));
    }
    assert(inject(packet(1,{0x80,0,0,0,0,0,0,0,2},0xa1,0xa2,0xf2)));
    assert(inject(packet(2,{0x70,0,0,0,2})));
    assert(inject(packet(3,{3,25,0,10,0,1,0})));
    assert(inject(packet(3,{0,1})));
    restoreWakeRx();
    assert(resumeWakeWorker());
    assert(suppressWakeReport(1,key.data(),key.size()));
    assert(suppressWakeReport(1,release.data(),3)); // short release ignored
    assert(suppressWakeReport(1,key.data(),key.size()));
    assert(suppressWakeReport(1,release.data(),release.size()));
    assert(!suppressWakeReport(1,key.data(),key.size()));
    assert(!suppressWakeReport(0x2f,nullptr,0));
    assert(suppressWakeReport(2,release.data(),4) && suppressWakeReport(3,release.data(),2));
    assert(!wakeHeld);
    arm(); assert(!inject(heartbeat)); restoreWakeRx(); // separate power-key wake
    polled(); assert(resumeWakeWorker() && !wakeHeld);
    arm(); assert(inject(join(keyDown,keyUp))); restoreWakeRx();
    assert(!suppressWakeReport(1,key.data(),key.size()));
    arm(); assert(inject(keyDown)); restoreWakeRx(); assert(resumeWakeWorker());
    for (unsigned i=0; i<100; ++i) {
        tick+=100;
        assert(suppressWakeReport(1,key.data(),key.size()));
    }
    tick+=1800; // release lost, no further repeated reports
    assert(!suppressWakeReport(1,key.data(),key.size()) && !wakeHeld);
}

void faults() {
    for (auto off:{kWakeMaster,kWakeSecondary,kWakeGate}) {
        reset(); publishRxForSleep(uart);
        hw.blocked=off; prepareWakeRx();
        assert(hw.openings==0 && (pogoWakeStatus()&3)==2);
        polled();
    }
    reset(); publishRxForSleep(uart); hw.badFifo=300;
    prepareWakeRx(); assert(hw.openings==0 && (pogoWakeStatus()&kWakeFifoError)); polled();
    reset(); publishRxForSleep(uart); arm(); hw.badFifo=0xd0000001u; // 5-byte tail
    assert(!consumeWakeRx() && !(rd32(uart,kWakeGate)&12u));
    restoreWakeRx(); prepareWakeRx(); polled();
    assert((pogoWakeStatus()&3)==2);
    reset(); publishRxForSleep(uart);
    hw.handler(nullptr);
    assert(!hw.enabled && (pogoWakeStatus()&3)==2);
    assert(!resumeWakeWorker() && hw.enabled);
    arm(); restoreWakeRx(); assert(resumeWakeWorker());
    hw.handler(nullptr);
    assert(!resumeWakeWorker() && !hw.enabled && (pogoWakeStatus()&3)==2);
    unpublishRxForSleep(); publishRxForSleep(uart); arm(); restoreWakeRx();
    assert(hw.attachCalls==1);
}
void wakesInBursts() {
    const auto space=packet(1,{0,0,0x2c,0,0,0,0,0});
    reset(); publishRxForSleep(uart);
    queue(space); arm(); // a stale key cannot wake and never enters the IRQ counters
    assert(wakeStats.before==space.size() && !wakeStats.irqs && !wakeStats.bytes);
    assert(!inject(heartbeat));
    // A second LAST asserted as the first frame was being drained.
    queue(heartbeat);
    hw.afterLastPop=[](){queue(keyDown);};
    assert(!consumeWakeRx());
    assert((rd32(uart,kGeniSIrqSt)&kWakeLast) && (rd32(uart,kGeniMIrqSt)&kWakeSecondaryFlag));
    assert(consumeWakeRx());
    queue(keyUp); restoreWakeRx();
    assert(wakeStats.bytes==heartbeat.size()*2+keyDown.size() && wakeStats.irqs==3);
    assert(wakeStats.reports.valid==3 && wakeStats.reports.heartbeat==2 &&
           wakeStats.reports.presses==1 && !wakeStats.reports.invalid);
    assert(wakeStats.late==keyUp.size() && !wakeHeld);
    polled(); arm();
    // A power-button wake only: late bytes cannot be reported as IRQ input.
    queue(join(space,keyUp)); restoreWakeRx();
    assert(!(pogoWakeStatus()&0x60) && !wakeStats.irqs && !wakeStats.bytes &&
           !wakeStats.reports.valid && wakeStats.late==space.size()+keyUp.size());
    polled(); arm();
    // Several watermark-only interrupts followed by an RX_LAST tail.
    for (unsigned cut=4;cut<space.size();cut+=4) {
        queue(Bytes(space.begin(),space.begin()+cut));
        hw.regs[kGeniSIrqSt/4]=1u<<26;
        assert((rd32(uart,kWakeSecondary)&(1u<<26)) && !consumeWakeRx());
        assert(inject(Bytes(space.begin()+cut,space.end())));
        assert(!inject(keyUp));
    }
    assert(!inject(heartbeat));
    auto bad=space; bad[10]^=1;
    assert(!inject(bad));
    for (unsigned bit:{9u,10u,11u,12u,24u,25u}) {
        hw.regs[kGeniSIrqSt/4]=1u<<bit;
        assert(!inject(space));
    }
    assert(inject(space));
    queue(keyUp); restoreWakeRx();
    assert(wakeStats.status&1u<<26);
    assert(wakeStats.errors==6 && wakeStats.reports.invalid==1 &&
           wakeStats.reports.heartbeat==1 && wakeStats.reports.presses==7);
    assert(!wakeHeld);
}
void fireTail() {
    hw.inRuntimeIRQ=true;
    hw.handler(nullptr);
    hw.inRuntimeIRQ=false;
}
void tailTests() {
    reset(); publishRxForSleep(uart);
    for (unsigned i=0;i<1000u;++i) {
        arm();
        assert(!wakeTailDeadline && !(pogoWakeStatus()&kWakeTailSeen));
        assert(!inject(heartbeat) && inject(join(keyDown,keyUp)));
        restoreWakeRx(true);
        assert(wakeTailDeadline==tick+250u);
        if (i&1u) assert(resumeWakeWorker());
        tick+=i%250u;
        fireTail();
        if (!(i&1u)) assert(resumeWakeWorker());
        assert(!wakeTailDeadline && hw.enabled && !hw.maskCalls);
        assert((pogoWakeStatus()&kWakeTailSeen) &&
               !(pogoWakeStatus()&(kWakeRetried|kWakeStray|kWakeFault)));
        polled();
    }
    fireTail(); // duplicate, not eligible for the generic worker retry
    assert(!hw.enabled && (pogoWakeStatus()&kWakeTailFault));
    assert(!resumeWakeWorker() && !hw.enabled);
    prepareWakeRx(); polled();
    unpublishRxForSleep(); publishRxForSleep(uart); arm();
    assert(inject(keyDown)); restoreWakeRx(true); tick+=250;
    fireTail(); assert(!hw.enabled && (pogoWakeStatus()&kWakeTailFault));
    assert(resumeWakeWorker() && !hw.enabled);

    // Power key or cover selected even though some pogo input was discarded.
    reset(); publishRxForSleep(uart); arm();
    assert(inject(keyDown)); restoreWakeRx(false);
    assert(!wakeTailDeadline); fireTail();
    assert(!hw.enabled && (pogoWakeStatus()&kWakeFault));
    assert(resumeWakeWorker() && hw.enabled && (pogoWakeStatus()&kWakeRetried));
    // A legitimate tail still has its own budget. It cannot erase a prior retry.
    arm(); assert(inject(join(keyDown,keyUp))); restoreWakeRx(true); fireTail();
    assert(resumeWakeWorker() && hw.enabled && (pogoWakeStatus()&kWakeRetried));
    fireTail(); assert(!resumeWakeWorker() && !hw.enabled);

    reset(); publishRxForSleep(uart); arm(); assert(!inject(heartbeat));
    queue(keyDown); restoreWakeRx(true); // no accepted IRQ report
    assert(!wakeTailDeadline && !(pogoWakeStatus()&kWakeAccepted));
    fireTail(); assert(!hw.enabled);
    reset(); publishRxForSleep(uart); arm(); assert(inject(keyDown));
    hw.blocked=kWakeGate; restoreWakeRx(true); // no quiet readback
    assert(!wakeTailDeadline && (pogoWakeStatus()&kWakeConfigError));
    fireTail(); assert(!hw.enabled && resumeWakeWorker() && !hw.enabled);

    reset(); publishRxForSleep(uart); arm(); assert(inject(keyDown));
    restoreWakeRx(true); assert(wakeTailDeadline);
    unpublishRxForSleep(); assert(!wakeTailDeadline); publishRxForSleep(uart);
    fireTail(); assert(!hw.enabled && !(pogoWakeStatus()&kWakeTailSeen));

    reset(); publishRxForSleep(uart); arm(); assert(inject(keyDown));
    restoreWakeRx(true); assert(wakeTailDeadline); assert(resumeWakeWorker());
    arm(); assert(!wakeTailDeadline); restoreWakeRx(false);
    fireTail(); assert(!hw.enabled && !(pogoWakeStatus()&kWakeTailSeen));
    puts("PASS 1000 confirmed 618 tails, zero UART I/O in IRQ, duplicate/expiry quarantine, "
         "power and cover, stale packets, gate failure, detach, bounded generic retry");
}
int main() {
    tailTests();
    wakesInBursts();
    ownership(); reports(); faults();
    puts("PASS pogo IRQ race, phase counts, WM and LAST, FIFO errors, Space, exclusive attach/rollback, GIC snapshot, 5000 heartbeats, split frames, "
         "CRC/address/tail, key/media/touch, held wake suppression, repeated sleep, FIFO/stray faults");
}
"""
with tempfile.TemporaryDirectory(prefix="plus37-pogo-") as directory:
    binary = Path(directory) / "test-wake"
    subprocess.run(
        ["clang++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wno-unused-const-variable",
         "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-I", pogo,
         "-x", "c++", "-", "-o", binary],
        input=source, text=True, check=True,
    )
    subprocess.run([binary], check=True)
