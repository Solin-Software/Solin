//go:build noaec

package main

import "errors"

// Built with -tags noaec: no echo canceller is linked; --echo-ref-port is refused.
const aecAvailable = false

type echoCanceller struct{ frames int }

func newEchoCanceller(rate, captureChannels, renderChannels int) (*echoCanceller, error) {
	return nil, errors.New("echo canceller: not built in (noaec)")
}

func (e *echoCanceller) Render([]float32)  {}
func (e *echoCanceller) Capture([]float32) {}
func (e *echoCanceller) Stats() aecStats   { return aecStats{} }
func (e *echoCanceller) Close()            {}
