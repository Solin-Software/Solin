//go:build windows

package main

import (
	"math/bits"
	"syscall"
	"unsafe"
)

var (
	kernel32 = syscall.NewLazyDLL("kernel32.dll")
	qpc      = kernel32.NewProc("QueryPerformanceCounter")
	qpf      = kernel32.NewProc("QueryPerformanceFrequency")
	qpcFreq  = func() uint64 {
		var f int64
		qpf.Call(uintptr(unsafe.Pointer(&f)))
		return uint64(f)
	}()
)

// libobs: QueryPerformanceCounter scaled to ns (util_mul_div64(counter, 1e9, freq)).
func monoClockNs() int64 {
	var c int64
	qpc.Call(uintptr(unsafe.Pointer(&c)))
	if qpcFreq == 0 {
		return 0
	}
	hi, lo := bits.Mul64(uint64(c), 1_000_000_000)
	q, _ := bits.Div64(hi, lo, qpcFreq)
	return int64(q)
}
