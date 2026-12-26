#pragma once
// Minimal public API declarations for the Windows arm64 build. macOS uses
// the iPhoneOS SDK. Use the toolchain NSObject definition, including isa.
#import <objc/NSObject.h>
typedef double NSTimeInterval;
typedef unsigned int uint32_t;
typedef unsigned long long uint64_t;
typedef struct {uint32_t numer,denom;} mach_timebase_info_data_t;
extern uint64_t mach_continuous_time(void);
extern int mach_timebase_info(mach_timebase_info_data_t *);
typedef struct CGPoint {double x,y;} CGPoint;
typedef struct CGSize {double width,height;} CGSize;
typedef struct CGRect {CGPoint origin; CGSize size;} CGRect;
@interface NSObject (LTMainThread)
-(void)performSelectorOnMainThread:(SEL)sel withObject:(id)obj waitUntilDone:(BOOL)wait;
@end
@class NSString, NSError, NSURL, NSData, WKWebsiteDataStore;
@interface NSString : NSObject
-(NSString *)stringByAppendingString:(NSString *)s;
-(instancetype)initWithData:(NSData *)d encoding:(NSUInteger)e;
+(instancetype)stringWithFormat:(NSString *)f,...;
+(instancetype)stringWithUTF8String:(const char *)bytes;
-(NSData *)dataUsingEncoding:(NSUInteger)encoding;
@property(readonly) const char *UTF8String;
@end
@interface NSNumber : NSObject
+(NSNumber *)numberWithBool:(BOOL)v;
+(NSNumber *)numberWithDouble:(double)v;
-(NSUInteger)unsignedIntegerValue;
-(BOOL)boolValue;
-(double)doubleValue;
+(NSNumber *)numberWithInt:(int)value;
@end
@interface NSDictionary : NSObject
+(instancetype)dictionary;
+(instancetype)dictionaryWithObjects:(const id[])v forKeys:(const id[])k count:(NSUInteger)n;
-(id)objectForKeyedSubscript:(id)key;
-(id)mutableCopy;
@end
@interface NSUUID : NSObject
+(NSUUID *)UUID;
@property(readonly) NSString *UUIDString;
@end
@interface NSDate : NSObject
+(NSDate *)date;
@property(readonly) double timeIntervalSince1970;
@end
@interface NSNotification : NSObject
@property(readonly) NSDictionary *userInfo;
@end
@interface NSNotificationCenter : NSObject
+(NSNotificationCenter *)defaultCenter;
-(void)addObserver:(id)o selector:(SEL)s name:(NSString *)name object:(id)object;
-(void)removeObserver:(id)o;
-(void)postNotificationName:(NSString *)name object:(id)object;
@end
@interface NSURL : NSObject
+(instancetype)URLWithString:(NSString *)string;
@property(readonly) NSString *absoluteString;
@property(readonly) NSString *scheme;
@end
@interface NSURLRequest : NSObject
@property(readonly) NSURL *URL;
@end
@interface NSBundle : NSObject
+(NSBundle *)mainBundle;
-(NSURL *)URLForResource:(NSString *)n withExtension:(NSString *)e;
-(id)objectForInfoDictionaryKey:(NSString *)key;
@property(readonly) NSString *bundlePath;
@property(readonly) NSString *executablePath;
@end
@interface NSUserDefaults : NSObject
+(NSUserDefaults *)standardUserDefaults;
-(BOOL)boolForKey:(NSString *)key;
-(void)setBool:(BOOL)value forKey:(NSString *)key;
@end
@interface NSError : NSObject
@property(readonly) NSInteger code;
@end
@interface NSTimer : NSObject
+(NSTimer *)timerWithTimeInterval:(double)t target:(id)o selector:(SEL)s userInfo:(id)i repeats:(BOOL)r;
-(void)invalidate;
@end
extern NSString *const NSRunLoopCommonModes;
@interface NSRunLoop : NSObject
+(NSRunLoop *)mainRunLoop;
-(void)addTimer:(NSTimer *)timer forMode:(NSString *)mode;
@end
@interface NSJSONSerialization : NSObject
+(NSData *)dataWithJSONObject:(id)obj options:(NSUInteger)o error:(NSError **)e;
@end
enum { NSUTF8StringEncoding=4 };
@protocol UIApplicationDelegate
@end
@protocol UIWindowSceneDelegate
@end
@interface UIResponder : NSObject
@end
@interface UIScene : UIResponder
@property(readonly) NSInteger activationState;
@end
@interface UIWindowScene : UIScene
@end
@interface UIColor : NSObject
+(UIColor *)colorWithRed:(double)r green:(double)g blue:(double)b alpha:(double)a;
@end
@interface UIView : UIResponder
@property(nonatomic, strong) UIColor *backgroundColor;
@property(nonatomic, getter=isOpaque) BOOL opaque;
@end
@interface UIViewController : UIResponder
@property(nonatomic,strong) UIView *view;
@end
@interface UIScrollView : UIView
@property(nonatomic) NSInteger contentInsetAdjustmentBehavior;
@end
@interface UIWindow : UIView
-(instancetype)initWithWindowScene:(UIWindowScene *)s;
@property(nonatomic,strong) UIViewController *rootViewController;
@property(readonly) UIWindowScene *windowScene;
-(void)makeKeyAndVisible;
@end
@interface UIDevice : NSObject
+(UIDevice *)currentDevice;
@property(readonly) NSString *systemVersion;
@property(nonatomic, getter=isBatteryMonitoringEnabled) BOOL batteryMonitoringEnabled;
@property(readonly) float batteryLevel;
@property(readonly) NSInteger batteryState;
@end
@class UISceneSession, UISceneConnectionOptions;
enum { UIScrollViewContentInsetAdjustmentNever = 2, UISceneActivationStateForegroundActive = 0 };
extern int UIApplicationMain(int,char **,NSString *,NSString *);
@protocol WKScriptMessageHandler
@end
@protocol WKNavigationDelegate
@end
@interface WKUserContentController : NSObject
-(void)addScriptMessageHandler:(id<WKScriptMessageHandler>)handler name:(NSString *)name;
-(void)removeScriptMessageHandlerForName:(NSString *)name;
@end
@interface WKWebViewConfiguration : NSObject
@property(readonly) WKUserContentController *userContentController;
@property(nonatomic,strong) WKWebsiteDataStore *websiteDataStore;
@property(nonatomic) BOOL allowsInlineMediaPlayback;
@property(nonatomic) NSUInteger mediaTypesRequiringUserActionForPlayback;
@end
@interface WKFrameInfo : NSObject
@property(readonly) BOOL isMainFrame;
@property(readonly) NSURLRequest *request;
@end
@interface WKScriptMessage : NSObject
@property(readonly) WKFrameInfo *frameInfo;
@property(readonly) id body;
@end
@interface WKWebView : UIView
-(instancetype)initWithFrame:(CGRect)frame configuration:(WKWebViewConfiguration *)config;
@property(nonatomic,weak) id<WKNavigationDelegate> navigationDelegate;
@property(readonly) UIScrollView *scrollView;
@property(readonly) WKWebViewConfiguration *configuration;
-(void)evaluateJavaScript:(NSString *)script completionHandler:(void (^)(id,NSError *))block;
@property(readonly) NSURL *URL;
-(id)loadHTMLString:(NSString *)string baseURL:(NSURL *)baseURL;
-(id)loadRequest:(NSURLRequest *)request;
@end
@protocol AVAudioPlayerDelegate
@end
@interface AVAudioPlayer : NSObject
-(instancetype)initWithContentsOfURL:(NSURL *)url error:(NSError **)e;
@property(nonatomic) NSInteger numberOfLoops;
@property(nonatomic,weak) id<AVAudioPlayerDelegate> delegate;
@property(readonly) double duration;
@property(readonly,getter=isPlaying) BOOL playing;
-(BOOL)play;
-(void)stop;
@property(nonatomic) NSTimeInterval currentTime;
@end
extern NSString *const AVAudioSessionInterruptionNotification;
extern NSString *const AVAudioSessionMediaServicesWereResetNotification;
extern NSString *const AVAudioSessionInterruptionTypeKey;
extern NSString *const AVAudioSessionCategoryPlayback;
enum {
 AVAudioSessionCategoryOptionMixWithOthers=1,
 AVAudioSessionSetActiveOptionNotifyOthersOnDeactivation=1,
 AVAudioSessionInterruptionTypeBegan=1
};
@interface AVAudioSession : NSObject
+(AVAudioSession *)sharedInstance;
-(BOOL)setCategory:(NSString *)category withOptions:(NSUInteger)o error:(NSError **)e;
-(BOOL)setActive:(BOOL)active error:(NSError **)e;
-(BOOL)setActive:(BOOL)active withOptions:(NSUInteger)o error:(NSError **)e;
@end

extern NSString *NSHomeDirectory(void);
extern NSString *const AVAudioSessionRouteChangeNotification;
extern NSString *const AVAudioSessionRouteChangeReasonKey;
extern NSString *const AVAudioSessionInterruptionReasonKey;
@interface NSThread : NSObject
-(instancetype)initWithTarget:(id)target selector:(SEL)selector object:(id)object;
@property NSUInteger stackSize;
-(void)start;
@end
@interface NSMutableDictionary : NSDictionary
-(void)setObject:(id)object forKeyedSubscript:(id)key;
@end
@interface NSProcessInfo : NSObject
+(NSProcessInfo *)processInfo;
@property(readonly, getter=isLowPowerModeEnabled) BOOL lowPowerModeEnabled;
@end

@interface NSData : NSObject
@property(readonly) const void *bytes;
@property(readonly) NSUInteger length;
@end
@interface NSMutableArray : NSObject
@property(readonly) NSUInteger count;
-(void)addObject:(id)object;
-(void)removeObjectAtIndex:(NSUInteger)index;
-(void)removeAllObjects;
-(NSString *)componentsJoinedByString:(NSString *)separator;
@end
@interface NSMutableURLRequest : NSURLRequest
+(instancetype)requestWithURL:(NSURL *)url;
-(void)setValue:(NSString *)value forHTTPHeaderField:(NSString *)name;
@end
@interface UIApplication : UIResponder
+(UIApplication *)sharedApplication;
@property(nonatomic,assign) id<UIApplicationDelegate> delegate;
-(void)openURL:(NSURL *)url options:(NSDictionary *)options completionHandler:(void (^)(BOOL))handler;
@end
typedef NSInteger WKNavigationActionPolicy;
enum { WKNavigationActionPolicyCancel=0, WKNavigationActionPolicyAllow=1,
       WKNavigationTypeLinkActivated=0, WKAudiovisualMediaTypeNone=0,
       AVAudioSessionRouteChangeReasonOldDeviceUnavailable=2 };
@interface WKNavigationAction : NSObject
@property(readonly) NSURLRequest *request;
@property(readonly) NSInteger navigationType;
@end
@interface WKWebsiteDataStore : NSObject
+(instancetype)nonPersistentDataStore;
@end

typedef int OSStatus;
typedef const void *CFTypeRef;
typedef const struct __CFDictionary *CFDictionaryRef;
enum { errSecSuccess=0, errSecItemNotFound=-25300 };
extern CFTypeRef const kSecClass, kSecClassGenericPassword, kSecAttrService, kSecAttrAccount;
extern CFTypeRef const kSecValueData, kSecReturnData, kSecAttrAccessible;
extern CFTypeRef const kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly;
extern OSStatus SecItemAdd(CFDictionaryRef, CFTypeRef *);
extern OSStatus SecItemCopyMatching(CFDictionaryRef, CFTypeRef *);
extern OSStatus SecItemDelete(CFDictionaryRef);
