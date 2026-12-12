package otelrabbitmq

import "runtime"

// runtimeGoexit ends the calling goroutine (the tests of the Goexit path).
func runtimeGoexit() { runtime.Goexit() }
