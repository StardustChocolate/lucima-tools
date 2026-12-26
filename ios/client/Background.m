#import "Background.h"
#import "Timing.h"

static NSString *const preference = @"LucimaBackgroundAudio";

static double seconds(void) {
    mach_timebase_info_data_t scale;
    mach_timebase_info(&scale);
    return (double)mach_continuous_time() * scale.numer / scale.denom / 1e9;
}

static NSString *power(void) {
    UIDevice *device = UIDevice.currentDevice;
    int level = device.batteryLevel < 0 ? -1 : (int)(device.batteryLevel * 100 + .5);
    return [NSString stringWithFormat:@"battery=%d charging=%d lowPower=%d", level,
            device.batteryState >= 2, NSProcessInfo.processInfo.lowPowerModeEnabled];
}

@implementation LTBackground {
    AVAudioPlayer *_player;
    NSTimer *_timer;
    NSMutableArray *_messages;
    NSString *_notice;
    double _audioStart, _nextSummary;
    BOOL _initialized, _background;
    unsigned _restarts;
    LTWindow _window;
}

+ (instancetype)shared {
    static LTBackground *instance;
    @synchronized (self) {
        if (!instance) instance = [LTBackground new];
        return instance;
    }
}

- (void)log:(NSString *)message {
    @synchronized (self) {
        if (!_messages) _messages = [NSMutableArray new];
        if (_messages.count >= 64) [_messages removeObjectAtIndex:0];
        // Preserve the event timestamp even if Python cannot flush until wake.
        [_messages addObject:[NSString stringWithFormat:@"at=%.3f %@", NSDate.date.timeIntervalSince1970, message]];
    }
}

- (NSString *)sample {
    @synchronized (self) {
        if (_background) LTPulse(&_window.python, seconds());
        if (!_messages.count) return @"";
        NSString *lines = [_messages componentsJoinedByString:@"\n"];
        [_messages removeAllObjects];
        return lines;
    }
}

- (void)activate {
    if (!_initialized) {
        _initialized = YES;
        NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
        [center addObserver:self selector:@selector(interruption:) name:AVAudioSessionInterruptionNotification object:nil];
        [center addObserver:self selector:@selector(route:) name:AVAudioSessionRouteChangeNotification object:nil];
        [center addObserver:self selector:@selector(reset:) name:AVAudioSessionMediaServicesWereResetNotification object:nil];
        BOOL enabled = [NSUserDefaults.standardUserDefaults boolForKey:preference];
        [self log:[NSString stringWithFormat:@"启动 iOS=%@ audioEnabled=%d",
                   UIDevice.currentDevice.systemVersion, enabled]];
        if (enabled) [self setEnabled:YES];
    } else if (_player && !_player.playing) {
        [self stop:@"音频播放已停止，请按需重新开启"];
    }
}

- (NSDictionary *)state {
    return @{@"playing": @(_player != nil && _player.playing), @"notice": _notice ?: @""};
}

- (void)setEnabled:(BOOL)enabled {
    if (!enabled) {
        [self stop:nil];
        return;
    }
    if (_player.playing) return;
    if (_player) [self stop:nil];
    _notice = nil;
    NSURL *url = [NSBundle.mainBundle URLForResource:@"waves" withExtension:@"wav"];
    NSError *error = nil;
    AVAudioSession *session = AVAudioSession.sharedInstance;
    AVAudioPlayer *player = url ? [[AVAudioPlayer alloc] initWithContentsOfURL:url error:&error] : nil;
    player.delegate = self;
    // The user controls the lifetime of the stream. No finite probe deadline.
    player.numberOfLoops = -1;
    if (!player || ![session setCategory:AVAudioSessionCategoryPlayback
                    withOptions:AVAudioSessionCategoryOptionMixWithOthers error:&error]
        || ![session setActive:YES error:&error] || ![player play]) {
        [session setActive:NO withOptions:AVAudioSessionSetActiveOptionNotifyOthersOnDeactivation error:NULL];
        [self log:[NSString stringWithFormat:@"播放启动失败 error=%ld", (long)error.code]];
        [self stop:@"音频启动失败，请检查设备音频输出"];
        return;
    }
    _player = player;
    _audioStart = seconds();
    [NSUserDefaults.standardUserDefaults setBool:YES forKey:preference];
    [self log:[NSString stringWithFormat:@"海浪播放开始 clip=%.2fs loops=-1 mix=1", player.duration]];
}

- (void)stop:(NSString *)reason {
    _notice = reason;
    [NSUserDefaults.standardUserDefaults setBool:NO forKey:preference];
    if (!_player) return;
    [self log:[NSString stringWithFormat:@"海浪播放停止 reason=%@ elapsed=%.2fs clipPosition=%.2fs background=%d",
               reason ?: @"手动关闭", seconds() - _audioStart, _player.currentTime, _background]];
    _player.delegate = nil;
    [_player stop];
    _player = nil;
    [AVAudioSession.sharedInstance setActive:NO
        withOptions:AVAudioSessionSetActiveOptionNotifyOthersOnDeactivation error:NULL];
    if (reason) [NSNotificationCenter.defaultCenter postNotificationName:@"LucimaAudioChanged" object:self];
}

- (void)interruption:(NSNotification *)note {
    if (!_player) return;
    if ([note.userInfo[AVAudioSessionInterruptionTypeKey] unsignedIntegerValue] == AVAudioSessionInterruptionTypeBegan) {
        [self log:[NSString stringWithFormat:@"系统音频中断 reason=%@", note.userInfo[AVAudioSessionInterruptionReasonKey] ?: @"未知"]];
        [self stop:@"音频被系统中断，请按需重新开启"];
    }
}

- (void)route:(NSNotification *)note {
    NSDictionary *event = @{@"at": @(seconds()), @"reason": note.userInfo[AVAudioSessionRouteChangeReasonKey] ?: @0};
    [self performSelectorOnMainThread:@selector(handleRoute:) withObject:event waitUntilDone:NO];
}

- (void)handleRoute:(NSDictionary *)event {
    double at = [event[@"at"] doubleValue];
    if (!_player || at < _audioStart) return;
    [self log:[NSString stringWithFormat:@"音频输出变化 reason=%@ elapsed=%.2fs", event[@"reason"], at - _audioStart]];
    if ([event[@"reason"] unsignedIntegerValue] == AVAudioSessionRouteChangeReasonOldDeviceUnavailable)
        [self stop:@"音频设备已断开，请按需重新开启"];
}

- (void)reset:(NSNotification *)note {
    if (_player) [self stop:@"系统音频服务已重置，请按需重新开启"];
}

- (void)audioPlayerDidFinishPlaying:(AVAudioPlayer *)player successfully:(BOOL)ok {
    if (_player == player) [self stop:ok ? @"音频意外结束，请按需重新开启" : @"音频播放失败"];
}

- (void)audioPlayerDecodeErrorDidOccur:(AVAudioPlayer *)player error:(NSError *)error {
    if (_player == player) {
        [self log:[NSString stringWithFormat:@"音频解码失败 error=%ld", (long)error.code]];
        [self stop:@"音频解码失败"];
    }
}

- (void)enter {
    if (_background) return;
    UIDevice.currentDevice.batteryMonitoringEnabled = YES;
    @synchronized (self) {
        _background = YES;
        _window = LTEnter(seconds());
        _nextSummary = _window.entered + 300;
    }
    [self log:[NSString stringWithFormat:@"进入后台 audio=%d %@", _player.playing, power()]];
    _timer = [NSTimer timerWithTimeInterval:1 target:self selector:@selector(tick:) userInfo:nil repeats:YES];
    [NSRunLoop.mainRunLoop addTimer:_timer forMode:NSRunLoopCommonModes];
}

- (void)summary:(NSString *)label at:(double)now {
    LTWindow w;
    @synchronized (self) { w = _window; }
    [self log:[NSString stringWithFormat:@"%@ background=%.1fs audio=%d clipPosition=%.2fs ticks/maxGap "
            "native=%u/%.2fs python=%u/%.2fs web=%u/%.2fs webRestarts=%u %@",
            label, now - w.entered, _player.playing, _player.currentTime,
            w.nativeClock.count, LTGap(w.nativeClock, now), w.python.count, LTGap(w.python, now),
            w.web.count, LTGap(w.web, now), _restarts, power()]];
}

- (void)leave {
    if (!_background) return;
    [_timer invalidate];
    _timer = nil;
    @synchronized (self) { _background = NO; }
    [self summary:@"返回前台" at:seconds()];
    UIDevice.currentDevice.batteryMonitoringEnabled = NO;
}

- (void)tick:(NSTimer *)timer {
    if (timer != _timer || !_background) return;
    double now = seconds();
    if (_player && !_player.playing) [self stop:@"检测到音频停播，请按需重新开启"];
    LTPulse(&_window.nativeClock, now);
    if (now >= _nextSummary) {
        [self summary:@"后台运行" at:now];
        _nextSummary = now + 300;
    }
}

- (void)webPulse {
    if (_background) LTPulse(&_window.web, seconds());
}

- (void)webRestart {
    _restarts++;
    [self log:[NSString stringWithFormat:@"网页进程退出 background=%d webRestarts=%u", _background, _restarts]];
}
@end
