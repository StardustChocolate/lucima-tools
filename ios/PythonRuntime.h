#pragma once
#import <Python/Python.h>
#ifdef LUCIMA_CROSS
#import "Apple.h"
#else
#import <UIKit/UIKit.h>
#endif

// Configure CPython once per app process. Import paths are all inside the
// signed bundle. The interpreter never runs a downloaded script or reads
// PYTHONPATH. All calls into Python occur off the UI thread.
static NSString *setupPython(void) {
    @synchronized (NSBundle.class) {
        if (Py_IsInitialized()) return nil;
        PyPreConfig pre;
        PyPreConfig_InitIsolatedConfig(&pre);
        pre.utf8_mode = 1;
        PyStatus status = Py_PreInitialize(&pre);
        if (PyStatus_Exception(status)) return @"Python 预初始化失败";
        PyConfig cfg;
        PyConfig_InitIsolatedConfig(&cfg);
        cfg.install_signal_handlers = 0;
        cfg.write_bytecode = 0;
        cfg.site_import = 0;
        cfg.module_search_paths_set = 1;
        NSBundle *bundle = NSBundle.mainBundle;
        NSString *root = bundle.bundlePath;
        NSString *home = [root stringByAppendingString:@"/python"];
        status = PyConfig_SetBytesString(&cfg, &cfg.home, home.UTF8String);
        if (!PyStatus_Exception(status))
            status = PyConfig_SetBytesString(&cfg, &cfg.executable, bundle.executablePath.UTF8String);
        const char *folders[] = {"/python/lib/python3.13", "/python/lib/python3.13/lib-dynload",
                                 "/app_packages", "/app"};
        for (unsigned i = 0; i < sizeof(folders) / sizeof(*folders) && !PyStatus_Exception(status); i++) {
            NSString *path = [root stringByAppendingString:[NSString stringWithUTF8String:folders[i]]];
            wchar_t *wide = Py_DecodeLocale(path.UTF8String, NULL);
            if (!wide) {
                PyConfig_Clear(&cfg);
                return @"Python 运行目录无效";
            }
            status = PyWideStringList_Append(&cfg.module_search_paths, wide);
            PyMem_RawFree(wide);
        }
        if (!PyStatus_Exception(status)) status = Py_InitializeFromConfig(&cfg);
        PyConfig_Clear(&cfg);
        if (PyStatus_Exception(status)) return @"Python 初始化失败，请检查框架签名和标准库";
        PyEval_SaveThread();
        return nil;
    }
}
