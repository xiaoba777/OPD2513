/* SPDX-License-Identifier: MIT */
/* Adapted from yzddmr6/onepluspad-2pro-macos (A830Governor.h) for OnePlus Pad 3 Pro (OPD2513 / Adreno 840). */
#ifndef ICELAND_GPU_GOVERNOR_H
#define ICELAND_GPU_GOVERNOR_H
#include <stdint.h>

#ifdef __cplusplus
/* The lowest GPU clock that keeps up, in kHz. Two things ask for one:
 *   the work: a window of time in which the GPU was busy for a share of it needs the clock that makes the share BusyTarget;
 *   the display: a frame worked on from since to done needs the clock that makes it for the first refresh any clock makes.
 * A video's frames come at every other refresh and leave the GPU idle for longer than one: no clock shows more of them, so each may take a
 * whole refresh, whenever it began. An animation that misses every other refresh looks the same, so this takes more than SlowFrames of them
 * that were asked to be in time. A frame of the interface in between counts against it, but does not end it.
 * Work with no display behind it has nothing to be in time for, and what waits for it is the CPU: at BusyTarget the GPU would be three
 * quarters of that wait, so it gets the clock that makes it less than half.
 * What was asked in the last Windows windows holds. Times are ns. */
class IcelandGpuGovernor {
public:
    enum : uint32_t {
        BusyTarget=750,                                /* permille: above it fewer seconds of a 120 Hz load reach 115 fps */
        BusyAlone=450,                                 /* without a display */
        BusyFull=900,                                  /* the window says nothing about how much more there is */
        FrameMargin=1100,
        Windows=6,                                     /* outlasts the pause that counts as idle: what a load asked for is there when it resumes */
        LateFrames=8,                                  /* in a row, for all the clock did */
        SlowFrames=8,                                  /* two refreshes apart or more, less two for each that is not */
        ResumeKhz=539000,                              /* Adreno 840 L10 (539 MHz, BW=3): smooth 120 Hz desktop wake without overshooting */
    };
    static constexpr uint64_t GiveUpNs=1000000000ULL;
    static constexpr uint64_t AloneNs=70000000ULL;     /* no frame done for this long: longer than from one to the next at 15 a second */

    void window(uint64_t now, uint32_t khz, uint32_t busy_permille)
    {
        resuming_=false;
        const uint32_t frame=__atomic_exchange_n(&frame_,0u,__ATOMIC_ACQ_REL);
        if(__atomic_load_n(&late_,__ATOMIC_ACQUIRE)>=LateFrames) {
            deaf_until_=now+GiveUpNs;
            __atomic_store_n(&late_,0u,__ATOMIC_RELEASE);
            for(Ask &ask:asks_)ask.frame=0;
        }
        __atomic_store_n(&deaf_,now<deaf_until_,__ATOMIC_RELEASE);
        __atomic_store_n(&unhurried_,busy_permille<500,__ATOMIC_RELEASE);
        const uint32_t target=now>__atomic_load_n(&shown_,__ATOMIC_ACQUIRE)+AloneNs?BusyAlone:BusyTarget;
        asks_[next_++%Windows]={busy_permille>=BusyFull?khz*2:uint32_t(uint64_t(khz)*busy_permille/target),frame};
    }
    void shown(uint64_t done)
    {
        if(done>__atomic_load_n(&shown_,__ATOMIC_ACQUIRE))__atomic_store_n(&shown_,done,__ATOMIC_RELEASE);
    }
    void frame(uint32_t khz, uint32_t top_khz, uint64_t since, uint64_t done, uint64_t due, uint64_t period)
    {
        if(done<=since || !period || !top_khz)return;
        const bool apart=last_ && since>=last_ && (since-last_>=period*3/2);
        last_=since;
        if(!apart)slow_-=slow_<2?slow_:2;
        else if(slow_<2*SlowFrames)++slow_;
        if(!khz)return;
        if(apart && slow_>SlowFrames && due<since+period && __atomic_load_n(&unhurried_,__ATOMIC_ACQUIRE))due=since+period;
        const uint64_t cycles=uint64_t(khz)*(done-since),soonest=since+cycles/top_khz+1;
        uint64_t by=__atomic_load_n(&deaf_,__ATOMIC_ACQUIRE)?due+period:due;
        if(by<soonest)by+=(soonest-by+period-1)/period*period;
        const uint32_t late=__atomic_load_n(&late_,__ATOMIC_ACQUIRE);
        __atomic_store_n(&late_,done<=due?0:late || by==due?late+1:0,__ATOMIC_RELEASE);
        uint64_t ask=cycles/(by-since)*FrameMargin/1000;
        if(ask>top_khz)ask=top_khz;
        if(ask>__atomic_load_n(&frame_,__ATOMIC_ACQUIRE))__atomic_store_n(&frame_,uint32_t(ask),__ATOMIC_RELEASE);
    }
    void pause() {resuming_=true;}
    uint32_t khz() const
    {
        uint32_t most=0;
        for(const Ask &ask:asks_)most=ask.work>most?ask.work:most,most=ask.frame>most?ask.frame:most;
        return !resuming_?most:most*2>ResumeKhz?most*2:ResumeKhz;
    }

private:
    struct Ask {uint32_t work,frame;} asks_[Windows]={};
    uint32_t next_=0;
    bool resuming_=false;
    uint32_t frame_=0;
    uint32_t late_=0;
    uint64_t last_=0;
    uint64_t shown_=0;
    uint32_t slow_=0;
    bool unhurried_=false;
    bool deaf_=false;
    uint64_t deaf_until_=0;
};
#endif
#endif
