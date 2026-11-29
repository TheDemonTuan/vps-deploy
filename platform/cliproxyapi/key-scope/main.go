// tdt-key-scope: a CLIProxyAPI plugin that limits restricted client keys to chosen models and
// accounts (scope.go). This file is only the C ABI of CPA's plugin host (examples/plugin in
// router-for-me/CLIProxyAPI v8.1.8): JSON in, a {"ok","result"|"error"} envelope out.
package main

/*
#include <stdint.h>
#include <stdlib.h>

typedef struct {
	void* ptr;
	size_t len;
} cliproxy_buffer;

typedef int (*cliproxy_host_call_fn)(void*, const char*, const uint8_t*, size_t, cliproxy_buffer*);
typedef void (*cliproxy_host_free_fn)(void*, size_t);

typedef struct {
	uint32_t abi_version;
	void* host_ctx;
	cliproxy_host_call_fn call;
	cliproxy_host_free_fn free_buffer;
} cliproxy_host_api;

typedef int (*cliproxy_plugin_call_fn)(char*, uint8_t*, size_t, cliproxy_buffer*);
typedef void (*cliproxy_plugin_free_fn)(void*, size_t);
typedef void (*cliproxy_plugin_shutdown_fn)(void);

typedef struct {
	uint32_t abi_version;
	cliproxy_plugin_call_fn call;
	cliproxy_plugin_free_fn free_buffer;
	cliproxy_plugin_shutdown_fn shutdown;
} cliproxy_plugin_api;

extern int cliproxyPluginCall(char*, uint8_t*, size_t, cliproxy_buffer*);
extern void cliproxyPluginFree(void*, size_t);
extern void cliproxyPluginShutdown(void);
*/
import "C"

import (
	"encoding/json"
	"unsafe"
)

const abiVersion = 1

func main() {}

//export cliproxy_plugin_init
func cliproxy_plugin_init(_ *C.cliproxy_host_api, plugin *C.cliproxy_plugin_api) C.int {
	if plugin == nil {
		return 1
	}
	plugin.abi_version = C.uint32_t(abiVersion)
	plugin.call = C.cliproxy_plugin_call_fn(C.cliproxyPluginCall)
	plugin.free_buffer = C.cliproxy_plugin_free_fn(C.cliproxyPluginFree)
	plugin.shutdown = C.cliproxy_plugin_shutdown_fn(C.cliproxyPluginShutdown)
	return 0
}

//export cliproxyPluginCall
func cliproxyPluginCall(method *C.char, request *C.uint8_t, requestLen C.size_t, response *C.cliproxy_buffer) C.int {
	if response == nil {
		return 1
	}
	response.ptr = nil
	response.len = 0
	if method == nil {
		write(response, errorEnvelope("invalid_method", "method is required"))
		return 1
	}
	var raw []byte
	if request != nil && requestLen > 0 {
		raw = C.GoBytes(unsafe.Pointer(request), C.int(requestLen))
	}
	out, ok := call(C.GoString(method), raw)
	write(response, out)
	if !ok {
		return 1
	}
	return 0
}

//export cliproxyPluginFree
func cliproxyPluginFree(ptr unsafe.Pointer, _ C.size_t) {
	if ptr != nil {
		C.free(ptr)
	}
}

//export cliproxyPluginShutdown
func cliproxyPluginShutdown() {
	policies.Store(nil)
}

// call answers one host call with its envelope. A panic refuses the request instead of
// failing open: CPA would otherwise skip this plugin and serve the request unchecked.
func call(method string, raw []byte) (out []byte, ok bool) {
	defer func() {
		if recovered := recover(); recovered != nil {
			if method == "request.intercept_before" || method == "request.intercept_after" {
				out, ok = okEnvelope(refuse(500, "key scope check failed", ""))
				return
			}
			out, ok = errorEnvelope("plugin_panic", "key scope plugin failed"), false
		}
	}()
	result, err := handle(method, raw)
	if err != nil {
		code := "plugin_error"
		if err == errUnknownMethod {
			code = "unknown_method"
		}
		return errorEnvelope(code, err.Error()), false
	}
	return okEnvelope(result)
}

func okEnvelope(result any) ([]byte, bool) {
	raw, err := json.Marshal(result)
	if err != nil {
		return errorEnvelope("plugin_error", err.Error()), false
	}
	out, _ := json.Marshal(struct {
		OK     bool            `json:"ok"`
		Result json.RawMessage `json:"result"`
	}{true, raw})
	return out, true
}

func errorEnvelope(code, message string) []byte {
	out, _ := json.Marshal(map[string]any{"ok": false, "error": map[string]string{"code": code, "message": message}})
	return out
}

func write(response *C.cliproxy_buffer, raw []byte) {
	if len(raw) == 0 {
		return
	}
	ptr := C.CBytes(raw)
	if ptr == nil {
		return
	}
	response.ptr = ptr
	response.len = C.size_t(len(raw))
}
