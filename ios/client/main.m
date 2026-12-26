#import "Background.h"
#ifndef LUCIMA_CROSS
#import <WebKit/WebKit.h>
#endif

extern NSDictionary *LTStartServer(NSString *key);

@interface LTScene : UIResponder <UIWindowSceneDelegate, WKScriptMessageHandler, WKNavigationDelegate>
@property(nonatomic, strong) UIWindow *window;
- (void)loadClient;
@end

@interface LTApp : UIResponder <UIApplicationDelegate>
@property(nonatomic, weak) LTScene *scene;
@property(nonatomic, strong) NSString *key;
@property(nonatomic, strong) NSDictionary *result;
@end

@implementation LTApp
- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)options {
    _key = NSUUID.UUID.UUIDString;
    NSThread *thread = [[NSThread alloc] initWithTarget:self selector:@selector(start:) object:_key];
    thread.stackSize = 8 * 1024 * 1024;
    [thread start];
    return YES;
}

- (void)start:(NSString *)key {
    @autoreleasepool {
        NSDictionary *result = LTStartServer(key);
        [self performSelectorOnMainThread:@selector(ready:) withObject:result waitUntilDone:NO];
    }
}

- (void)ready:(NSDictionary *)result {
    self.result = result;
    [self.scene loadClient];
}
@end

static LTApp *app(void) {
    return (LTApp *)UIApplication.sharedApplication.delegate;
}

@implementation LTScene {
    WKWebView *_web;
    NSURL *_home;
    BOOL _reload;
}

- (void)scene:(UIScene *)scene willConnectToSession:(UISceneSession *)session
      options:(UISceneConnectionOptions *)options {
    WKWebViewConfiguration *config = [WKWebViewConfiguration new];
    config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
    config.allowsInlineMediaPlayback = YES;
    config.mediaTypesRequiringUserActionForPlayback = WKAudiovisualMediaTypeNone;
    [config.userContentController addScriptMessageHandler:self name:@"lucima"];
    _web = [[WKWebView alloc] initWithFrame:(CGRect){0} configuration:config];
    _web.navigationDelegate = self;
    _web.opaque = NO;
    _web.scrollView.contentInsetAdjustmentBehavior = UIScrollViewContentInsetAdjustmentNever;
    UIViewController *controller = [UIViewController new];
    controller.view = _web;
    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.backgroundColor = [UIColor colorWithRed:.028 green:.043 blue:.078 alpha:1];
    self.window.rootViewController = controller;
    [self.window makeKeyAndVisible];
    app().scene = self;
    [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(audioStateChanged:)
                                              name:@"LucimaAudioChanged" object:nil];
    [self loadClient];
}

- (void)loadClient {
    if (!_web) return;
    _reload = NO;
    NSDictionary *result = app().result;
    if (!result || result[@"error"]) {
        NSString *detail = result[@"error"] ?: @"正在启动本地服务…";
        NSString *page = [NSString stringWithFormat:
            @"<meta name=viewport content='width=device-width, initial-scale=1'>"
            "<body style='background:#070b14;color:#a7b4c9;display:grid;place-items:center;text-align:center;"
            "margin:0;font:14px -apple-system;height:100vh'><div><h2 style='color:#ff8db6'>LucimaTools</h2>%@</div>",
            detail];
        [_web loadHTMLString:page baseURL:nil];
        return;
    }
    // Restore audio only once the server and its settings UI are available.
    if (self.window.windowScene.activationState == UISceneActivationStateForegroundActive)
        [LTBackground.shared activate];
    _home = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%@/", result[@"port"]]];
    NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:_home];
    [request setValue:app().key forHTTPHeaderField:@"X-Lucima-Launch"];
    [_web loadRequest:request];
}

- (void)webView:(WKWebView *)webView decidePolicyForNavigationAction:(WKNavigationAction *)action
        decisionHandler:(void (^)(WKNavigationActionPolicy))decision {
    NSURL *url = action.request.URL;
    BOOL local = [_home isEqual:url] || [url.absoluteString isEqual:@"about:blank"];
    if (!local && action.navigationType == WKNavigationTypeLinkActivated && [url.scheme isEqual:@"https"])
        [UIApplication.sharedApplication openURL:url options:[NSDictionary dictionary] completionHandler:nil];
    decision(local ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
}

- (void)webViewWebContentProcessDidTerminate:(WKWebView *)webView {
    [LTBackground.shared webRestart];
    _reload = YES;
    if (self.window.windowScene.activationState == UISceneActivationStateForegroundActive) [self loadClient];
}

- (void)sceneDidEnterBackground:(UIScene *)scene { [LTBackground.shared enter]; }
- (void)sceneWillEnterForeground:(UIScene *)scene { [LTBackground.shared leave]; }
- (void)sceneDidBecomeActive:(UIScene *)scene {
    if (_reload) [self loadClient];
    else if (_home) {
        [LTBackground.shared activate];
        [self sendAudioState];
    }
}

- (void)sceneDidDisconnect:(UIScene *)scene {
    if (app().scene == self) app().scene = nil;
    [NSNotificationCenter.defaultCenter removeObserver:self];
    [_web.configuration.userContentController removeScriptMessageHandlerForName:@"lucima"];
    _web.navigationDelegate = nil;
    _web = nil;
    self.window = nil;
}

- (void)audioStateChanged:(NSNotification *)note {
    if (self.window.windowScene.activationState == UISceneActivationStateForegroundActive)
        [self sendAudioState];
}

- (void)sendAudioState {
    if (!_home || ![_home isEqual:_web.URL]) return;
    NSData *data = [NSJSONSerialization dataWithJSONObject:LTBackground.shared.state options:0 error:NULL];
    NSString *json = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    if (json) [_web evaluateJavaScript:[NSString stringWithFormat:@"window.onLucimaAudio?.(%@)", json]
                    completionHandler:nil];
}

- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
    if (!message.frameInfo.isMainFrame || ![_home isEqual:message.frameInfo.request.URL]
        || ![message.body isKindOfClass:NSDictionary.class]) return;
    NSDictionary *body = message.body;
    NSString *op = body[@"op"];
    if ([op isEqual:@"pulse"]) {
        [LTBackground.shared webPulse];
        return;
    }
    if ([op isEqual:@"audio"] && [body[@"enabled"] isKindOfClass:NSNumber.class]
        && self.window.windowScene.activationState == UISceneActivationStateForegroundActive)
        [LTBackground.shared setEnabled:[body[@"enabled"] boolValue]];
    [self sendAudioState];
}
@end

int main(int argc, char **argv) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, @"LTApp");
    }
}
