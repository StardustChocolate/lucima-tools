#import <UIKit/UIKit.h>
#import <WebKit/WebKit.h>
#import <AVFoundation/AVFoundation.h>
#import "Runtime.h"

static int batteryPercent(void) {
    float value = UIDevice.currentDevice.batteryLevel;
    return value < 0 ? -1 : (int)(value * 100 + .5);
}

@interface LTApp : UIResponder <UIApplicationDelegate>
@end
@implementation LTApp
@end

@interface LTScene : UIResponder <UIWindowSceneDelegate, WKScriptMessageHandler,
                                  WKNavigationDelegate, AVAudioPlayerDelegate, LTWorkerDelegate>
@property(nonatomic, strong) UIWindow *window;
@end

@implementation LTScene {
    WKWebView *_web;
    AVAudioPlayer *_player;
    NSTimer *_timer;
    Probe _probe;
    BOOL _audio, _background, _ready;
    NSString *_runID, *_notice;
    NSDate *_started;
    double _nextSave;
    LTWorker *_worker;
    NSTimer *_preflight;
    NSDictionary *_checks;
    NSString *_mode;
    NSInteger _duration, _port;
    int _pageRestarts, _webSent, _webOK, _batteryStart;
    NSInteger _pendingFetch;
    BOOL _charged, _lowPower, _frontDone, _frontOK;
    NSMutableDictionary *_milestones;
    NSDictionary *_end, *_lastRoute;
    NSInteger _routeCount, _playCount;
}

- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session
      options:(UISceneConnectionOptions *)options {
    WKWebViewConfiguration *config = [WKWebViewConfiguration new];
    [config.userContentController addScriptMessageHandler:self name:@"probe"];
    _web = [[WKWebView alloc] initWithFrame:(CGRect){0} configuration:config];
    _web.navigationDelegate = self;
    _web.opaque = NO;
    _web.scrollView.contentInsetAdjustmentBehavior = UIScrollViewContentInsetAdjustmentNever;
    UIViewController *controller = [UIViewController new];
    controller.view = _web;
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.backgroundColor = [UIColor colorWithRed:.028 green:.043 blue:.078 alpha:1];
    self.window.overrideUserInterfaceStyle = UIUserInterfaceStyleDark;
    self.window.rootViewController = controller;
    [self.window makeKeyAndVisible];
    NSNotificationCenter *nc = NSNotificationCenter.defaultCenter;
    [nc addObserver:self selector:@selector(interrupted:) name:AVAudioSessionInterruptionNotification object:nil];
    [nc addObserver:self selector:@selector(mediaReset:) name:AVAudioSessionMediaServicesWereResetNotification object:nil];
    [nc addObserver:self selector:@selector(routeChanged:) name:AVAudioSessionRouteChangeNotification object:nil];
    NSString *stage = LTInterruptedStage();
    if (stage) {
        _mode = @"combined";
        _notice = [NSString stringWithFormat:@"上次自检中断 · %@", stage];
    }
    [self loadPage];
}

- (void)loadPage {
    _ready = NO;
    NSURL *page = [NSBundle.mainBundle URLForResource:@"index" withExtension:@"html"];
    [_web loadFileURL:page allowingReadAccessToURL:page.URLByDeletingLastPathComponent];
}

- (void)webViewWebContentProcessDidTerminate:(WKWebView *)webView {
    _ready = NO;
    _pageRestarts++;
    _pendingFetch = 0;
    // A WebKit failure is itself a result; keep measuring the native worker.
    if (!_background) [self loadPage];
}

- (void)sceneDidDisconnect:(UIScene *)scene {
    _ready = NO;
    [self finish:@"窗口已断开"];
    [NSNotificationCenter.defaultCenter removeObserver:self];
    [_web.configuration.userContentController removeScriptMessageHandlerForName:@"probe"];
    _web.navigationDelegate = nil;
    _web = nil;
    self.window = nil;
}

- (void)sceneDidEnterBackground:(UIScene *)scene {
    _background = YES;
    if (!_timer) return;
    double now = nowSeconds();
    enterBackground(&_probe, now);
    [_worker enterAt:now];
    [self save:now result:@"上次未正常结束，数据截至最后一次保存"];
}

- (void)sceneWillEnterForeground:(UIScene *)scene {
    _background = NO;
    _pendingFetch = 0;
    if (!_ready) [self loadPage];
    if (_timer) {
        double now = nowSeconds();
        leaveBackground(&_probe, now);
        [_worker leaveAt:now];
        if (now >= _probe.deadline) {
            [self finish:@"返回前台时已到期"];
            return;
        }
    }
    [self render];
}

- (void)sceneDidBecomeActive:(UIScene *)scene {
    if (_preflight && _frontDone) [self startPlayback];
}

// No background task assertions or JS evaluations in the background, even in
// the control group. Both audio modes use the same finite playback session.
- (BOOL)prepareAudio:(NSInteger)seconds error:(NSError **)error {
    NSURL *sound = [NSBundle.mainBundle URLForResource:@"waves" withExtension:@"wav"];
    if (!sound) return NO;
    _player = [[AVAudioPlayer alloc] initWithContentsOfURL:sound error:error];
    if (!_player || _player.duration < 1) return NO;
    _player.delegate = self;
    _playCount = (NSInteger)(seconds / _player.duration + .5);
    if (_playCount < 1) return NO;
    _player.numberOfLoops = _playCount - 1;
    AVAudioSession *session = AVAudioSession.sharedInstance;
    return [session setCategory:AVAudioSessionCategoryPlayback
                   withOptions:AVAudioSessionCategoryOptionMixWithOthers error:error]
        && [session setActive:YES error:error];
}

- (void)releaseAudio {
    if (!_player) return;
    _player.delegate = nil;
    [_player stop];
    _player = nil;
    [AVAudioSession.sharedInstance setActive:NO
        withOptions:AVAudioSessionSetActiveOptionNotifyOthersOnDeactivation error:NULL];
}

- (void)interrupted:(NSNotification *)note {
    // AVAudioSession delivers interruptions on the main thread.
    if (_player && _timer &&
        [note.userInfo[AVAudioSessionInterruptionTypeKey] unsignedIntegerValue] == AVAudioSessionInterruptionTypeBegan) {
        NSNumber *code = note.userInfo[AVAudioSessionInterruptionReasonKey];
        NSString *source = code ? [NSString stringWithFormat:@"系统音频中断通知（原因 %ld）", (long)code.integerValue]
                                : @"系统音频中断通知";
        [self finish:@"音频被系统中断" at:nowSeconds() source:source];
    }
}

- (void)routeChanged:(NSNotification *)note {
    // This notification may arrive on a secondary thread. Never store device
    // names or identifiers, or apply a queued event to a subsequent run.
    NSDictionary *event = @{@"at": @(nowSeconds()), @"code": note.userInfo[AVAudioSessionRouteChangeReasonKey] ?: @0};
    [self performSelectorOnMainThread:@selector(recordRoute:) withObject:event waitUntilDone:NO];
}

- (void)recordRoute:(NSDictionary *)event {
    double at = [event[@"at"] doubleValue];
    if (!_player || !_timer || at < _probe.start || at >= _probe.deadline) return;
    _routeCount++;
    _lastRoute = @{@"at": @(at - _probe.start), @"code": event[@"code"]};
}

- (void)mediaReset:(NSNotification *)note {
    [self performSelectorOnMainThread:@selector(audioStopped:) withObject:@"系统音频服务重置" waitUntilDone:NO];
}

- (void)audioStopped:(NSString *)reason {
    if (_player) [self finish:reason];
}

- (void)audioPlayerDidFinishPlaying:(AVAudioPlayer *)player successfully:(BOOL)ok {
    if (player != _player || !_timer) return;
    [self completeAt:nowSeconds() playbackOK:ok
             source:ok ? @"播放器完成回调（成功）" : @"播放器完成回调（失败）"];
}

- (void)completeAt:(double)now playbackOK:(BOOL)ok source:(NSString *)source {
    NSString *reason;
    switch (probeCompletion(&_probe, now, ok)) {
        case ProbeAudioFailed: reason = @"音频播放失败"; break;
        case ProbeAudioEarly: reason = @"音频提前结束"; break;
        case ProbeElapsed: reason = @"到时结束"; break;
        case ProbeResumedLate: reason = @"恢复执行时已到期"; break;
    }
    [self finish:reason at:now source:source];
}

- (void)audioPlayerDecodeErrorDidOccur:(AVAudioPlayer *)player error:(NSError *)error {
    if (player == _player) [self finish:@"音频解码失败"];
}

- (void)start:(NSInteger)seconds mode:(NSString *)mode {
    if (_runID || _background || self.window.windowScene.activationState != UISceneActivationStateForegroundActive) return;
    if (seconds != 180 && seconds != 600 && seconds != 4200) return;
    if (![mode isEqual:@"combined"] && ![mode isEqual:@"audio"] && ![mode isEqual:@"control"]) return;
    _duration = seconds;
    _mode = mode;
    _audio = ![mode isEqual:@"control"];
    _runID = NSUUID.UUID.UUIDString;
    _checks = nil;
    _milestones = [NSMutableDictionary new];
    _end = _lastRoute = nil;
    _routeCount = _playCount = 0;
    _frontDone = _frontOK = NO;
    _port = 0;
    _pageRestarts = _webSent = _webOK = 0;
    _pendingFetch = 0;
    if ([mode isEqual:@"combined"]) {
        LTSetPreflightStage(@"创建测试线程");
        _notice = @"正在启动 Python，请稍候…";
        _preflight = [NSTimer timerWithTimeInterval:45 target:self
                       selector:@selector(preflightTimeout:) userInfo:nil repeats:NO];
        [NSRunLoop.mainRunLoop addTimer:_preflight forMode:NSRunLoopCommonModes];
        _worker = [LTWorker new];
        [_worker prepare:seconds delegate:self];
        [self render];
        return;
    }
    [self startPlayback];
}

- (void)preflightTimeout:(NSTimer *)timer {
    if (timer == _preflight) [self finish:@"自检超时，未开始计时。请检查网络权限和框架签名"];
}

- (void)worker:(LTWorker *)worker report:(NSDictionary *)data {
    if (worker != _worker || !_runID) return;
    NSString *kind = data[@"kind"];
    if ([kind isEqual:@"error"]) {
        [self finish:[NSString stringWithFormat:@"%@ 检查失败 · %@", data[@"stage"], data[@"error"]]];
    } else if ([kind isEqual:@"checking"] && _preflight) {
        _notice = [NSString stringWithFormat:@"正在检查 %@…", data[@"stage"]];
        [self render];
    } else if ([kind isEqual:@"prepared"] && _preflight) {
        LTSetPreflightStage(@"网页与 Python 连接");
        _checks = data[@"results"];
        _port = [data[@"port"] integerValue];
        _notice = @"正在检查网页与 Python 之间的连接…";
        [self render];
    } else if ([kind isEqual:@"sample"] && _timer) {
        _checks = data[@"results"];
        [self save:nowSeconds() result:@"上次未正常结束，数据截至最后一次保存"];
    }
}

- (void)startPlayback {
    if (_timer || !_runID || _background ||
        self.window.windowScene.activationState != UISceneActivationStateForegroundActive) return;
    [_preflight invalidate];
    _preflight = nil;
    if (_worker) LTSetPreflightStage(@"启动音频与计时");
    NSError *error = nil;
    if (_audio && ![self prepareAudio:_duration error:&error]) {
        [self finish:[@"音频启动失败，" stringByAppendingString:error.localizedDescription ?: @"请检查设备音频输出"]];
        return;
    }
    // Anchor the deadline just before play, not after playback and battery
    // setup. Both the callback and the timer use this exact same clock.
    _started = NSDate.date;
    double now = nowSeconds();
    if (_audio && ![_player play]) {
        [self finish:@"音频启动失败，请检查设备音频输出"];
        return;
    }
    UIDevice.currentDevice.batteryMonitoringEnabled = YES;
    _batteryStart = batteryPercent();
    _charged = UIDevice.currentDevice.batteryState >= 2;
    _lowPower = NSProcessInfo.processInfo.lowPowerModeEnabled;
    _probe = (Probe){.start = now, .deadline = now + _duration};
    [_worker beginAt:now];
    _notice = nil;
    _timer = [NSTimer timerWithTimeInterval:1 target:self selector:@selector(tick:) userInfo:nil repeats:YES];
    [NSRunLoop.mainRunLoop addTimer:_timer forMode:NSRunLoopCommonModes];
    [self save:now result:@"上次未正常结束，数据截至最后一次保存"];
    if (_worker) LTSetPreflightStage(nil);
    [self render];
}

- (void)tick:(NSTimer *)timer {
    if (timer != _timer) return;
    double now = nowSeconds();
    if (now >= _probe.deadline) {
        [self completeAt:now playbackOK:YES source:@"原生计时器"];
        return;
    }
    if (_player && !_player.playing) {
        [self finish:@"播放已停止" at:now source:@"原生计时器检测到停播"];
        return;
    }
    recordPulse(&_probe, &_probe.native, now);
    if (_worker) {
        // Only take a sample near the real cutoff. Never manufacture snapshots
        // for earlier periods if iOS wakes the process after a long suspension.
        int minute = (int)((now - _probe.start) / 60);
        if ((minute == 3 || minute == 10 || minute == 60) && now - _probe.start - minute * 60 < 3) {
            NSString *key = [NSString stringWithFormat:@"%d", minute];
            if (!_milestones[key]) {
                Probe copy = _probe;
                leaveBackground(&copy, now);
                Pulse py = [_worker snapshotAt:now];
                _milestones[key] = @{@"at": @(now - copy.start), @"background": @(copy.backgroundSeconds),
                                    @"native": @(copy.native.ticks), @"python": @(py.ticks),
                                    @"web": @(copy.web.ticks), @"battery": @(batteryPercent())};
            }
        }
    }
    if (now >= _nextSave) [self save:now result:@"上次未正常结束，数据截至最后一次保存"];
    [self render];
}

- (NSDictionary *)summary:(double)now result:(NSString *)result {
    Probe snapshot = _probe;
    leaveBackground(&snapshot, now);
    if (_batteryStart < 0) _batteryStart = batteryPercent();
    _charged |= UIDevice.currentDevice.batteryState >= 2;
    _lowPower |= NSProcessInfo.processInfo.lowPowerModeEnabled;
    NSMutableDictionary *data = [@{
        @"version": [NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleShortVersionString"],
        @"mode": _mode, @"restarts": @(_pageRestarts),
        @"batteryStart": @(_batteryStart), @"batteryEnd": @(batteryPercent()),
        @"charged": @(_charged), @"lowPower": @(_lowPower),
        @"audio": @(_audio), @"start": @(_started.timeIntervalSince1970),
        @"limit": @(snapshot.deadline - snapshot.start),
        @"elapsed": @(probeTime(&snapshot, now) - snapshot.start),
        @"background": @(snapshot.backgroundSeconds),
        @"nativeCount": @(snapshot.native.ticks), @"webCount": @(snapshot.web.ticks),
        @"nativeGap": @(snapshot.native.maxGap), @"webGap": @(snapshot.web.maxGap),
        @"result": result
    } mutableCopy];
    if (_end) data[@"end"] = _end;
    if (_lastRoute) {
        data[@"lastRoute"] = _lastRoute;
        data[@"routeCount"] = @(_routeCount);
    }
    if (_worker) {
        Pulse python = [_worker snapshotAt:now];
        data[@"checks"] = _checks;
        data[@"pythonCount"] = @(python.ticks);
        data[@"pythonGap"] = @(python.maxGap);
        data[@"pageSent"] = @(_webSent);
        data[@"pageOK"] = @(_webOK);
        data[@"pageReady"] = @(_frontOK);
        data[@"milestones"] = _milestones;
    }
    return data;
}

- (void)save:(double)now result:(NSString *)result {
    [NSUserDefaults.standardUserDefaults setObject:[self summary:now result:result]
                                           forKey:_mode];
    _nextSave = now + 15;
}

- (void)finish:(NSString *)reason {
    [self finish:reason at:nowSeconds() source:nil];
}

- (void)finish:(NSString *)reason at:(double)now source:(NSString *)source {
    if (!_runID) return;
    BOOL measured = _timer != nil;
    if (measured) {
        // Store the actual event time even if it is past the test's cutoff.
        // Counts and elapsed time remain capped at the requested duration.
        NSMutableDictionary *end = [@{@"at": @(now - _probe.start), @"background": @(_background),
                                       @"source": source ?: reason} mutableCopy];
        if (_player) {
            end[@"clip"] = @(_player.duration);
            end[@"plays"] = @(_playCount);
            end[@"position"] = @(_player.currentTime);
        }
        _end = end;
    }
    [_preflight invalidate];
    _preflight = nil;
    [_timer invalidate];
    _timer = nil;
    _runID = nil;
    [_worker cancel];
    if (_worker && !measured) LTSetPreflightStage(nil);
    [self releaseAudio];
    if (measured) {
        leaveBackground(&_probe, now);
        [_worker leaveAt:now];
        [self save:now result:reason];
        UIDevice.currentDevice.batteryMonitoringEnabled = NO;
    }
    _worker = nil;
    _checks = nil;
    _port = 0;
    _notice = reason;
    [self render];
}

- (void)render {
    if (!_ready || _background) return;
    NSUserDefaults *defaults = NSUserDefaults.standardUserDefaults;
    NSDictionary *empty = [NSDictionary dictionary];
    NSDictionary *payload = @{
        @"run": _runID ?: @"", @"notice": _notice ?: @"",
        @"noticeMode": _mode ?: @"",
        @"preparing": @(_preflight != nil), @"port": @(_port),
        @"system": UIDevice.currentDevice.systemVersion,
        @"current": _timer ? [self summary:nowSeconds() result:@"测试中"] : empty,
        @"combined": [defaults dictionaryForKey:@"combined"] ?: empty,
        @"control": [defaults dictionaryForKey:@"control"] ?: empty,
        @"audio": [defaults dictionaryForKey:@"audio"] ?: empty
    };
    NSData *data = [NSJSONSerialization dataWithJSONObject:payload options:0 error:NULL];
    NSString *json = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    if (json) [_web evaluateJavaScript:[NSString stringWithFormat:@"receive(%@)", json] completionHandler:nil];
}

- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
    if (!message.frameInfo.isMainFrame || !message.frameInfo.request.URL.isFileURL ||
        ![message.body isKindOfClass:NSDictionary.class]) return;
    NSDictionary *body = message.body;
    NSString *op = body[@"op"];
    if ([op isEqual:@"pulse"]) {
        if (_timer && [_runID isEqual:body[@"run"]]) recordPulse(&_probe, &_probe.web, nowSeconds());
    } else if ([op isEqual:@"webcheck"]) {
        if (_preflight && _checks && !_frontDone && [_runID isEqual:body[@"run"]]) {
            _frontOK = [body[@"ok"] boolValue];
            _frontDone = YES;
            [self startPlayback];
        }
    } else if ([op isEqual:@"fetch"] || [op isEqual:@"reply"]) {
        if (!_timer || !_worker || !_probe.background || ![_runID isEqual:body[@"run"]] ||
            nowSeconds() >= _probe.deadline) return;
        NSInteger seq = [body[@"seq"] integerValue];
        if ([op isEqual:@"fetch"] && seq > 0) {
            _pendingFetch = seq;
            _webSent++;
        } else if (seq > 0 && _pendingFetch == seq) {
            _pendingFetch = 0;
            if ([body[@"ok"] boolValue]) _webOK++;
        }
    } else if ([op isEqual:@"ready"]) {
        _ready = YES;
        [self render];
    } else if (!_background && [op isEqual:@"start"]) {
        [self start:[body[@"seconds"] integerValue] mode:body[@"mode"]];
    } else if ([op isEqual:@"stop"] && [_runID isEqual:body[@"run"]]) {
        [self finish:_preflight ? @"自检已取消" : @"手动结束"];
    } else if (!_background && [op isEqual:@"copy"] && [body[@"text"] isKindOfClass:NSString.class]) {
        UIPasteboard.generalPasteboard.string = body[@"text"];
        [_web evaluateJavaScript:@"copied()" completionHandler:nil];
    }
}
@end

int main(int argc, char **argv) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, @"LTApp");
    }
}
