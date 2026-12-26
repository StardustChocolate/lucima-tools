#include "client/Timing.h"

#define CHECK(test) do { if (!(test)) return __LINE__; } while (0)

int main(void) {
    LTWindow active = LTEnter(100);
    for (unsigned i = 1; i <= 4200; ++i) {
        LTPulse(&active.nativeClock, 100 + i);
        LTPulse(&active.python, 100 + i);
        if (i % 2 == 0) LTPulse(&active.web, 100 + i);
    }
    CHECK(active.nativeClock.count == 4200 && LTGap(active.nativeClock, 4300) == 1);
    CHECK(active.python.count == 4200 && LTGap(active.python, 4300) == 1);
    CHECK(active.web.count == 2100 && LTGap(active.web, 4300) == 2);

    // A suspended interval must count towards the longest gap, including
    // the interval before the first and after the last observed callback.
    LTWindow suspended = LTEnter(5000);
    LTPulse(&suspended.nativeClock, 5001);
    LTPulse(&suspended.nativeClock, 5178);
    LTPulse(&suspended.nativeClock, 5179);
    CHECK(suspended.nativeClock.count == 3 && LTGap(suspended.nativeClock, 5180) == 177);
    LTPulse(&suspended.python, 5179);
    LTPulse(&suspended.python, 5001);
    CHECK(suspended.python.count == 1 && LTGap(suspended.python, 5180) == 179);
    CHECK(suspended.web.count == 0 && LTGap(suspended.web, 5180) == 180);
    CHECK(LTGap(suspended.python, 5400) == 221);
    return 0;
}
