#import <Python/Python.h>
#import "Runtime.h"

static NSString *stagePath(void) {
    return [NSHomeDirectory() stringByAppendingString:@"/Library/Caches/LucimaPreflight.txt"];
}

NSString *LTInterruptedStage(void) {
    NSString *stage = [NSString stringWithContentsOfFile:stagePath() encoding:NSUTF8StringEncoding error:NULL];
    return stage.length ? stage : nil;
}

void LTSetPreflightStage(NSString *stage) {
    // Defaults may not be flushed yet if the next instruction terminates the
    // process. An empty marker clears the previous attempt on success/cancel.
    [(stage ?: @"") writeToFile:stagePath() atomically:YES encoding:NSUTF8StringEncoding error:NULL];
}

#import "../PythonRuntime.h"

@interface LTWorker ()
- (PyObject *)clockWithTick:(BOOL)tick;
@end

// Python child threads can briefly outlive a stopped test (e.g. DNS lookup).
// The capsule retains this run only. No message may start a subsequent run.
static const char *const clockName = "Lucima.clock";

static void releaseClock(PyObject *capsule) {
    @autoreleasepool {
        LTWorker *worker = (__bridge_transfer LTWorker *)PyCapsule_GetPointer(capsule, clockName);
        (void)worker;
    }
}

static PyObject *readClock(PyObject *capsule, PyObject *tick) {
    @autoreleasepool {
        LTWorker *worker = (__bridge LTWorker *)PyCapsule_GetPointer(capsule, clockName);
        if (!worker) return NULL;
        return [worker clockWithTick:tick == Py_True];
    }
}

static PyMethodDef clockMethod = {"clock", readClock, METH_O, NULL};

@implementation LTWorker {
    __weak id<LTWorkerDelegate> _delegate;
    NSInteger _duration;
    Probe _timing;
    int _segment;
    BOOL _cancelled;
}

- (void)prepare:(NSInteger)seconds delegate:(id<LTWorkerDelegate>)delegate {
    _duration = seconds;
    _delegate = delegate;
    NSThread *thread = [[NSThread alloc] initWithTarget:self selector:@selector(execute:) object:nil];
    thread.stackSize = 8 * 1024 * 1024;
    [thread start];
}

- (void)beginAt:(double)now {
    @synchronized (self) {
        _timing = (Probe){.start = now, .deadline = now + _duration};
    }
}

- (void)enterAt:(double)now {
    @synchronized (self) {
        if (!_timing.background) _segment++;
        enterBackground(&_timing, now);
    }
}

- (void)leaveAt:(double)now {
    @synchronized (self) { leaveBackground(&_timing, now); }
}

- (Pulse)snapshotAt:(double)now {
    @synchronized (self) {
        Probe copy = _timing;
        leaveBackground(&copy, now);
        return copy.python;
    }
}

- (void)cancel {
    @synchronized (self) { _cancelled = YES; }
}

- (BOOL)markStage:(NSString *)stage {
    @synchronized (self) {
        // A stopped worker may still be unwinding after a blocking call.
        if (_cancelled || _timing.start) return NO;
        LTSetPreflightStage(stage);
        return YES;
    }
}

- (PyObject *)clockWithTick:(BOOL)tick {
    double now, start;
    int segment, cancelled;
    @synchronized (self) {
        now = nowSeconds();
        start = _timing.start;
        segment = _timing.background ? _segment : 0;
        cancelled = _cancelled;
        if (tick && !cancelled) recordPulse(&_timing, &_timing.python, now);
    }
    return Py_BuildValue("(ddii)", now, start, segment, cancelled);
}

- (void)deliver:(NSDictionary *)payload {
    [_delegate worker:self report:payload];
}

- (void)notify:(NSDictionary *)payload {
    [self performSelectorOnMainThread:@selector(deliver:) withObject:payload waitUntilDone:NO];
}

- (void)runtimeFailure:(NSString *)reason {
    [self notify:@{@"kind":@"error", @"stage":@"Python", @"error":reason}];
}

- (void)execute:(id)unused {
    @autoreleasepool {
        if (![self markStage:@"初始化 Python"]) return;
        NSString *failure = setupPython();
        if (failure) {
            [self runtimeFailure:failure];
            return;
        }
        if (![self markStage:@"载入 Python 测试模块"]) return;
        PyGILState_STATE gil = PyGILState_Ensure();
        PyObject *module = PyImport_ImportModule("scenario");
        PyObject *capsule = PyCapsule_New((__bridge_retained void *)self, clockName, releaseClock);
        PyObject *clock = capsule ? PyCFunction_NewEx(&clockMethod, capsule, NULL) : NULL;
        PyObject *iterator = module && clock
            ? PyObject_CallMethod(module, "report", "Oi", clock, (int)_duration) : NULL;
        PyObject *item;
        while (iterator && (item = PyIter_Next(iterator))) {
            @autoreleasepool {
                const char *json = PyUnicode_AsUTF8(item);
                NSString *text = json ? [NSString stringWithUTF8String:json] : nil;
                Py_DECREF(item);
                NSData *bytes = [text dataUsingEncoding:NSUTF8StringEncoding];
                id result = bytes ? [NSJSONSerialization JSONObjectWithData:bytes options:0 error:NULL] : nil;
                if (![result isKindOfClass:NSDictionary.class]) {
                    [self runtimeFailure:@"结果格式异常"];
                    break;
                }
                if ([result[@"kind"] isEqual:@"checking"] && ![self markStage:result[@"stage"]]) break;
                [self notify:result];
            }
        }
        if (PyErr_Occurred()) {
            PyObject *exception = PyErr_GetRaisedException();
            NSString *detail = @"无法执行测试模块";
            if (exception) {
                detail = [NSString stringWithUTF8String:Py_TYPE(exception)->tp_name];
                if (PyErr_GivenExceptionMatches(exception, PyExc_ImportError)) {
                    PyObject *name = PyObject_GetAttrString(exception, "name");
                    if (name && PyUnicode_Check(name)) {
                        const char *s = PyUnicode_AsUTF8(name);
                        if (s) detail = [NSString stringWithFormat:@"%@ %s", detail, s];
                    }
                    Py_XDECREF(name);
                }
                Py_DECREF(exception);
            }
            PyErr_Clear();
            [self runtimeFailure:detail];
        }
        Py_XDECREF(iterator);
        Py_XDECREF(clock);
        Py_XDECREF(capsule);
        Py_XDECREF(module);
        PyGILState_Release(gil);
    }
}
@end
