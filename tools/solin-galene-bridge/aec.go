//go:build !noaec

package main

// #cgo pkg-config: solin-webrtc-apm
// #cgo CXXFLAGS: -std=c++17
// #include <stdlib.h>
// #include "aec_shim.h"
import "C"

import (
	"errors"
	"unsafe"
)

const aecAvailable = true

// echoCanceller wraps WebRTC's AEC3 for 10 ms blocks of interleaved float32.
// Not safe for concurrent use: render and capture are fed from one goroutine.
type echoCanceller struct {
	p            *C.solin_aec
	capCh, renCh int
	frames       int // samples per channel in a 10 ms block
}

func newEchoCanceller(rate, captureChannels, renderChannels int) (*echoCanceller, error) {
	p := C.solin_aec_new(C.int(rate), C.int(captureChannels), C.int(renderChannels))
	if p == nil {
		return nil, errors.New("echo canceller: initialisation failed")
	}
	return &echoCanceller{p: p, capCh: captureChannels, renCh: renderChannels, frames: rate / 100}, nil
}

// Render feeds one 10 ms block of the reference (frames*renderChannels samples).
func (e *echoCanceller) Render(block []float32) {
	if len(block) < e.frames*e.renCh {
		return
	}
	C.solin_aec_render(e.p, (*C.float)(unsafe.Pointer(&block[0])))
}

// Capture cleans one 10 ms block of the capture in place (frames*captureChannels samples).
func (e *echoCanceller) Capture(block []float32) {
	if len(block) < e.frames*e.capCh {
		return
	}
	C.solin_aec_capture(e.p, (*C.float)(unsafe.Pointer(&block[0])))
}

func (e *echoCanceller) Stats() aecStats {
	var s C.solin_aec_stats
	C.solin_aec_get_stats(e.p, &s)
	return aecStats{
		HasDelay: s.has_delay != 0, DelayMs: int(s.delay_ms),
		HasERLE: s.has_erle != 0, ERLE: float64(s.erle_db),
		HasERL: s.has_erl != 0, ERL: float64(s.erl_db),
	}
}

func (e *echoCanceller) Close() {
	if e.p != nil {
		C.solin_aec_free(e.p)
		e.p = nil
	}
}
