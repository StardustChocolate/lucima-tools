#pragma once
// The compiler may use fixed ivar offsets for direct NSObject subclasses.
// Never substitute an empty root declaration when cross-compiling.
#import <objc/NSObject.h>
#import <UIKit/UIKit.h>
#import <mach/mach_time.h>
#import "Probe.h"

static inline double nowSeconds(void) {
    mach_timebase_info_data_t scale;
    mach_timebase_info(&scale);
    return (double)mach_continuous_time() * scale.numer / scale.denom / 1e9;
}

// Only a short preflight stage name is saved. A process exit cannot run a
// completion callback, so this is written before each operation starts.
NSString *LTInterruptedStage(void);
void LTSetPreflightStage(NSString *stage);

@class LTWorker;
@protocol LTWorkerDelegate
- (void)worker:(LTWorker *)worker report:(NSDictionary *)data;
@end

@interface LTWorker : NSObject
- (void)prepare:(NSInteger)seconds delegate:(id<LTWorkerDelegate>)delegate;
- (void)beginAt:(double)now;
- (void)enterAt:(double)now;
- (void)leaveAt:(double)now;
- (Pulse)snapshotAt:(double)now;
- (void)cancel;
@end
