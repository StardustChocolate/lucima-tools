#include "Probe.h"

#define CHECK(expression) do { if (!(expression)) return __LINE__; } while (0)

int main(void) {
    Probe p = {.start = 10, .deadline = 190};
    recordPulse(&p, &p.native, 12);
    CHECK(p.native.ticks == 0);
    enterBackground(&p, 15);
    enterBackground(&p, 16);
    for (int i = 16; i <= 46; ++i) {
        recordPulse(&p, &p.native, i);
        if (i < 20) recordPulse(&p, &p.web, i);
        if (i < 35) recordPulse(&p, &p.python, i);
    }
    // A checkpoint captures trailing silence without changing the running test.
    Probe copy = p;
    leaveBackground(&copy, 47);
    CHECK(copy.native.maxGap == 1 && copy.web.maxGap == 28);
    CHECK(copy.python.ticks == 19 && copy.python.maxGap == 13);
    CHECK(p.background && p.backgroundSeconds == 0);
    leaveBackground(&p, 47);
    leaveBackground(&p, 49);
    CHECK(p.backgroundSeconds == 32 && p.native.ticks == 31 && p.web.ticks == 4);
    // No callbacks before the app returns. Don't count foreground time,
    // extrapolate past the deadline, or synthesize missing pulses.
    enterBackground(&p, 110);
    recordPulse(&p, &p.native, 199);
    recordPulse(&p, &p.python, 221);
    leaveBackground(&p, 220);
    CHECK(p.backgroundSeconds == 112 && p.native.maxGap == 80 && p.web.maxGap == 80);
    CHECK(p.native.ticks == 31 && p.web.ticks == 4);
    CHECK(p.python.ticks == 19 && p.python.maxGap == 80);
    enterBackground(&p, 230);
    CHECK(!p.background);
    Probe q = {.start = 100, .deadline = 4300};
    enterBackground(&q, 101);
    recordPulse(&q, &q.native, 102);
    recordPulse(&q, &q.native, 3703);
    leaveBackground(&q, 3705);
    CHECK(q.native.ticks == 2 && q.native.maxGap == 3601);
    CHECK(q.web.ticks == 0 && q.web.maxGap == 3604);
    // A player reporting success at 15:38 used to pass a 70-minute run.
    CHECK(probeCompletion(&q, q.start + 938.7, 1) == ProbeAudioEarly);
    CHECK(probeCompletion(&q, q.start + 938.7, 0) == ProbeAudioFailed);
    CHECK(probeCompletion(&q, q.deadline - .001, 1) == ProbeAudioEarly);
    CHECK(probeCompletion(&q, q.deadline, 1) == ProbeElapsed);
    CHECK(probeCompletion(&q, q.deadline, 0) == ProbeAudioFailed);
    CHECK(probeCompletion(&q, q.deadline + 3, 1) == ProbeElapsed);
    CHECK(probeCompletion(&q, q.deadline + 3.01, 1) == ProbeResumedLate);
    return 0;
}
