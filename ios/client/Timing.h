#pragma once

// Account for both ends of an actual background interval. A late wake-up is
// one observed tick, never a batch of synthetic ticks for the missed seconds.
typedef struct {
    double last, longest;
    unsigned count;
} LTClock;

typedef struct {
    double entered;
    LTClock nativeClock, python, web;
} LTWindow;

static inline LTWindow LTEnter(double now) {
    LTClock clock = {.last = now};
    return (LTWindow){now, clock, clock, clock};
}

static inline double LTGap(LTClock clock, double now) {
    double gap = now - clock.last;
    return gap > clock.longest ? gap : clock.longest;
}

static inline void LTPulse(LTClock *clock, double now) {
    if (now < clock->last) return;
    clock->longest = LTGap(*clock, now);
    clock->last = now;
    clock->count++;
}
