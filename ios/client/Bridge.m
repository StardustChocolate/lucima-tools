#import "Background.h"
#import "../PythonRuntime.h"
#ifndef LUCIMA_CROSS
#import <Security/Security.h>
#endif

// These functions are registered only with the embedded interpreter. Neither
// the WebKit message handler nor the HTTP API exposes a Keychain operation.
static NSMutableDictionary *item(const char *account, const char *reference) {
    NSString *service = [@"com.openrubi.lucimatools." stringByAppendingString:
                        [NSString stringWithUTF8String:reference]];
    return [@{(__bridge id)kSecClass: (__bridge id)kSecClassGenericPassword,
              (__bridge id)kSecAttrService: service,
              (__bridge id)kSecAttrAccount: [NSString stringWithUTF8String:account]} mutableCopy];
}

static PyObject *store(PyObject *module, PyObject *args) {
    const char *account, *reference, *value;
    if (!PyArg_ParseTuple(args, "sss", &account, &reference, &value)) return NULL;
    @autoreleasepool {
        NSMutableDictionary *fields = item(account, reference);
        fields[(__bridge id)kSecValueData] = [[NSString stringWithUTF8String:value] dataUsingEncoding:NSUTF8StringEncoding];
        fields[(__bridge id)kSecAttrAccessible] = (__bridge id)kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly;
        OSStatus status = SecItemAdd((__bridge CFDictionaryRef)fields, NULL);
        if (status != errSecSuccess) return PyErr_Format(PyExc_OSError, "Keychain write (%d)", (int)status);
        Py_RETURN_NONE;
    }
}

static PyObject *readItem(PyObject *module, PyObject *args) {
    const char *account, *reference;
    if (!PyArg_ParseTuple(args, "ss", &account, &reference)) return NULL;
    @autoreleasepool {
        NSMutableDictionary *query = item(account, reference);
        query[(__bridge id)kSecReturnData] = @YES;
        CFTypeRef result = NULL;
        OSStatus status = SecItemCopyMatching((__bridge CFDictionaryRef)query, &result);
        NSData *bytes = (__bridge_transfer NSData *)result;
        if (status != errSecSuccess || !bytes) return PyErr_Format(PyExc_OSError, "Keychain read (%d)", (int)status);
        return PyUnicode_DecodeUTF8(bytes.bytes, (Py_ssize_t)bytes.length, "strict");
    }
}

static PyObject *removeItem(PyObject *module, PyObject *args) {
    const char *account, *reference;
    if (!PyArg_ParseTuple(args, "ss", &account, &reference)) return NULL;
    @autoreleasepool {
        NSDictionary *query = item(account, reference);
        OSStatus status = SecItemDelete((__bridge CFDictionaryRef)query);
        if (status != errSecSuccess && status != errSecItemNotFound)
            return PyErr_Format(PyExc_OSError, "Keychain removal (%d)", (int)status);
        Py_RETURN_NONE;
    }
}

static PyObject *sample(PyObject *module, PyObject *unused) {
    @autoreleasepool {
        return PyUnicode_FromString([LTBackground.shared sample].UTF8String);
    }
}

static PyMethodDef methods[] = {
    {"store", store, METH_VARARGS, NULL},
    {"read", readItem, METH_VARARGS, NULL},
    {"remove", removeItem, METH_VARARGS, NULL},
    {"sample", sample, METH_NOARGS, NULL},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef native = {
    PyModuleDef_HEAD_INIT, .m_name = "_lucima_ios", .m_size = -1, .m_methods = methods,
};

static PyObject *createModule(void) {
    return PyModule_Create(&native);
}

// Called once per process on a dedicated NSThread. The threaded server owns
// its lifetime independently of scene or WebKit teardown.
NSDictionary *LTStartServer(NSString *key) {
    if (PyImport_AppendInittab("_lucima_ios", createModule) < 0)
        return @{@"error": @"原生模块注册失败"};
    NSString *error = setupPython();
    if (error) return @{@"error": error};
    PyGILState_STATE gil = PyGILState_Ensure();
    PyObject *entry = PyImport_ImportModule("ios_entry");
    int debug = [[NSBundle.mainBundle objectForInfoDictionaryKey:@"LucimaDebug"] boolValue];
    PyObject *result = entry ? PyObject_CallMethod(entry, "start", "ssi",
                       NSHomeDirectory().UTF8String, key.UTF8String, debug) : NULL;
    long port = result ? PyLong_AsLong(result) : -1;
    Py_XDECREF(result);
    Py_XDECREF(entry);
    if (port < 1 || port > 65535 || PyErr_Occurred()) {
        PyObject *exception = PyErr_GetRaisedException();
        error = @"本地服务启动失败";
        if (exception) {
            const char *type = Py_TYPE(exception)->tp_name;
            PyObject *name = PyObject_GetAttrString(exception, "name");
            const char *module = name && PyUnicode_Check(name) ? PyUnicode_AsUTF8(name) : NULL;
            error = [NSString stringWithFormat:@"%@ · %s %s", error, type, module ?: ""];
            Py_XDECREF(name);
            Py_DECREF(exception);
        }
        PyErr_Clear();
    }
    PyGILState_Release(gil);
    return error ? @{@"error": error} : @{@"port": @((int)port)};
}
