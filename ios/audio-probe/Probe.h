#pragma once

// Sample only between the actual background and foreground callbacks. The
// source clock must include device sleep. A late timer never creates catch-up
// ticks and time beyond the selected duration is excluded from the result.
typedef struct {
    double last, maxGap;
    unsigned ticks;
} Pulse;

typedef struct {
    double start, deadline, entered, backgroundSeconds;
    int background;
    Pulse native, web, python;
} Probe;

static inline double probeTime(const Probe *p, double now) {
    return now < p->deadline ? now : p->deadline;
}

// A successful AVAudioPlayer callback describes the player, not the probe.
// Only the continuous clock establishes whether the test reached its limit.
typedef enum {
    ProbeAudioFailed, ProbeAudioEarly, ProbeElapsed, ProbeResumedLate
} ProbeCompletion;

static inline ProbeCompletion probeCompletion(const Probe *p, double now, int playbackOK) {
    if (!playbackOK) return ProbeAudioFailed;
    if (now < p->deadline) return ProbeAudioEarly;
    return now - p->deadline > 3 ? ProbeResumedLate : ProbeElapsed;
}

static inline void enterBackground(Probe *p, double now) {
    if (p->background || now >= p->deadline) return;
    p->background = 1;
    p->entered = p->native.last = p->web.last = p->python.last = now;
}

static inline void measureGap(Pulse *pulse, double now) {
    double gap = now - pulse->last;
    if (gap > pulse->maxGap) pulse->maxGap = gap;
}

static inline void recordPulse(Probe *p, Pulse *pulse, double now) {
    if (!p->background || now >= p->deadline || now < pulse->last) return;
    measureGap(pulse, now);
    pulse->last = now;
    pulse->ticks++;
}

static inline void leaveBackground(Probe *p, double now) {
    if (!p->background) return;
    double end = probeTime(p, now);
    measureGap(&p->native, end);
    measureGap(&p->web, end);
    measureGap(&p->python, end);
    p->backgroundSeconds += end - p->entered;
    p->background = 0;
}
