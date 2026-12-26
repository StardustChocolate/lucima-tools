#pragma once
#ifdef LUCIMA_CROSS
#import "Apple.h"
#else
#import <UIKit/UIKit.h>
#import <AVFoundation/AVFoundation.h>
#import <mach/mach_time.h>
#endif

// UI operations run on the main thread. Only sample and log cross the Python
// boundary. They never call UIKit or wait for a web page to respond.
@interface LTBackground : NSObject <AVAudioPlayerDelegate>
+ (instancetype)shared;
- (void)activate;
- (void)enter;
- (void)leave;
- (void)webPulse;
- (void)webRestart;
- (void)setEnabled:(BOOL)enabled;
- (NSDictionary *)state;
- (NSString *)sample;
@end
