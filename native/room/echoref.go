package main

// Hall echo cancellation.
//
// `receive` plays the remote participants into the hall; the hall's microphones
// (and, without a mix-minus, the sound desk itself) send that sound back in the
// hall feed, so it would reach the program a second time and the participant
// would hear their own voice late. `receive` therefore sends what it plays, as
// mono float32 at 48 kHz stamped with libobs' clock, to `publish` over loopback
// UDP (--echo-ref-addr / --echo-ref-port). `publish` keeps it on a timeline and
// runs the program audio through WebRTC's AEC3 with the reference taken at the
// same timestamps (minus the hall feed's sync offset, --echo-delay-ms), leaving
// AEC3 only the acoustic and device delay to find.
//
// Datagram: "SREF" | pts int64 ns big endian (when the first sample plays) |
// count uint16 big endian | count float32 little endian samples.

import (
	"encoding/binary"
	"fmt"
	"log"
	"math"
	"net"
	"sync"
	"time"
)

const (
	refMagic        = "SREF"
	refHeader       = 4 + 8 + 2
	refMaxSamples   = 960 // per datagram (20 ms), well under a loopback MTU
	refRate         = opusRate
	refTimelineSecs = 4
	// sampleClock: a stamp further than this from the clock is reset to it (a
	// stall, a device restart); within it, drift is corrected one sample at a time
	// once the smoothed error passes refDeadband (callback jitter stays below it).
	refReanchor = 50 * time.Millisecond
	refDeadband = time.Millisecond
)

func samplePos(ns int64) int64 {
	// Round to the nearest sample at 48 kHz.
	const second = int64(time.Second)
	// Absolute monotonic timestamps exceed the direct product after 53 hours.
	return ns/second*refRate + (ns%second*refRate+second/2)/second
}

// ── receive side ─────────────────────────────────────────────────────────────

// sampleClock stamps a continuous stream of samples with the system clock, as
// libobs does for its sources: stamps advance with the sample count, so a callback
// that runs a little early or late changes nothing, and the device's own clock
// drift (tens of ppm) is followed by moving the stamps one sample at a time.
type sampleClock struct {
	set     bool
	baseNs  int64 // the stamp of sample 0
	pos     int64 // samples stamped so far
	errNs   float64
	shifted int // one-sample corrections so far (for tests)
}

// Stamp returns the stamp of the next n samples, the first of which the clock
// says is at now.
func (c *sampleClock) Stamp(now int64, n int) int64 {
	elapsed := c.pos/refRate*int64(time.Second) + c.pos%refRate*int64(time.Second)/refRate
	pts := c.baseNs + elapsed
	diff := now - pts
	switch {
	case !c.set || absNs(diff) > int64(refReanchor):
		c.baseNs = now - elapsed
		c.set, c.errNs, pts = true, 0, now
	default:
		c.errNs += (float64(diff) - c.errNs) / 64
		if math.Abs(c.errNs) > float64(refDeadband) {
			step := int64(time.Second / refRate)
			if c.errNs < 0 {
				step = -step
			}
			c.baseNs += step
			c.errNs -= float64(step)
			c.shifted++
			pts += step
		}
	}
	c.pos += int64(n)
	return pts
}

// refSender sends the played audio (downmixed to mono) as reference datagrams.
// Send is called from the audio device callback: no allocation, no blocking
// beyond a loopback datagram write.
type refSender struct {
	conn     *net.UDPConn
	channels int
	mono     []float32
	buf      []byte
	clock    sampleClock

	errLogged bool
}

func newRefSender(addr string, channels int) (*refSender, error) {
	raddr, err := net.ResolveUDPAddr("udp", addr)
	if err != nil {
		return nil, fmt.Errorf("--echo-ref-addr: %w", err)
	}
	if !raddr.IP.IsLoopback() || raddr.Port == 0 {
		return nil, fmt.Errorf("--echo-ref-addr requires a loopback address and port")
	}
	conn, err := net.DialUDP("udp", nil, raddr)
	if err != nil {
		return nil, fmt.Errorf("--echo-ref-addr: %w", err)
	}
	return &refSender{
		conn: conn, channels: channels,
		mono: make([]float32, refMaxSamples),
		buf:  make([]byte, refHeader+4*refMaxSamples),
	}, nil
}

func (s *refSender) Close() { _ = s.conn.Close() }

// Send sends interleaved samples that start playing now.
func (s *refSender) Send(interleaved []float32, now int64) {
	frames := len(interleaved) / s.channels
	if frames == 0 {
		return
	}
	start := s.clock.Stamp(now, frames)
	for off := 0; off < frames; off += refMaxSamples {
		n := min(refMaxSamples, frames-off)
		for i := 0; i < n; i++ {
			var sum float32
			base := (off + i) * s.channels
			for c := 0; c < s.channels; c++ {
				sum += interleaved[base+c]
			}
			s.mono[i] = sum / float32(s.channels)
		}
		pts := start + int64(time.Duration(off)*time.Second/refRate)
		copy(s.buf, refMagic)
		binary.BigEndian.PutUint64(s.buf[4:], uint64(pts))
		binary.BigEndian.PutUint16(s.buf[12:], uint16(n))
		for i := 0; i < n; i++ {
			binary.LittleEndian.PutUint32(s.buf[refHeader+4*i:], math.Float32bits(s.mono[i]))
		}
		if _, err := s.conn.Write(s.buf[:refHeader+4*n]); err != nil && !s.errLogged {
			// Nobody listening (publish not running) is fine; log once.
			s.errLogged = true
			log.Printf("echo reference: %v", err)
		}
	}
}

func absNs(v int64) int64 {
	if v < 0 {
		return -v
	}
	return v
}

// ── publish side ─────────────────────────────────────────────────────────────

// refTimeline holds the last few seconds of reference audio by absolute sample
// position on libobs' clock. Positions never written read as silence.
type refTimeline struct {
	mu      sync.Mutex
	samples []float32
	pos     []int64 // the absolute position each slot holds, -1 when empty
	packets int64
	newest  int64 // the highest position written + 1
}

func newRefTimeline(seconds int) *refTimeline {
	n := seconds * refRate
	t := &refTimeline{samples: make([]float32, n), pos: make([]int64, n)}
	for i := range t.pos {
		t.pos[i] = -1
	}
	return t
}

func (t *refTimeline) Write(ptsNs int64, mono []float32) {
	start := samplePos(ptsNs)
	n := int64(len(t.samples))
	t.mu.Lock()
	for i, v := range mono {
		p := start + int64(i)
		slot := ((p % n) + n) % n
		t.samples[slot] = v
		t.pos[slot] = p
	}
	t.packets++
	if end := start + int64(len(mono)); end > t.newest {
		t.newest = end
	}
	t.mu.Unlock()
}

// Read fills out with the reference from absolute position start. It reports
// whether any of it was non-silent.
func (t *refTimeline) Read(start int64, out []float32) bool {
	n := int64(len(t.samples))
	active := false
	t.mu.Lock()
	for i := range out {
		p := start + int64(i)
		slot := ((p % n) + n) % n
		if t.pos[slot] == p {
			out[i] = t.samples[slot]
			if out[i] != 0 {
				active = true
			}
		} else {
			out[i] = 0
		}
	}
	t.mu.Unlock()
	return active
}

func (t *refTimeline) Packets() int64 {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.packets
}

// Listen receives reference datagrams on conn until it is closed.
func (t *refTimeline) Listen(conn *net.UDPConn) {
	buf := make([]byte, 64*1024)
	mono := make([]float32, refMaxSamples)
	for {
		n, err := conn.Read(buf)
		if err != nil {
			return
		}
		if n < refHeader || string(buf[:4]) != refMagic {
			continue
		}
		pts := int64(binary.BigEndian.Uint64(buf[4:]))
		count := int(binary.BigEndian.Uint16(buf[12:]))
		if count > refMaxSamples || refHeader+4*count > n {
			continue
		}
		for i := 0; i < count; i++ {
			mono[i] = math.Float32frombits(binary.LittleEndian.Uint32(buf[refHeader+4*i:]))
		}
		t.Write(pts, mono[:count])
	}
}

// aecStats is what the stats event reports about the echo canceller.
type aecStats struct {
	HasDelay bool
	DelayMs  int
	HasERLE  bool
	ERLE     float64
	HasERL   bool
	ERL      float64
}

// echoStage cleans the program audio (interleaved stereo, 48 kHz, stamped with
// libobs' clock) of the reference's echo, 10 ms at a time.
type echoStage struct {
	aec      *echoCanceller
	timeline *refTimeline
	offsetNs int64 // the hall feed's sync offset: its sound is stamped this much late
	ref      []float32
	block    int // frames per 10 ms

	blocks int

	mu         sync.Mutex
	lastActive time.Time
	last       aecStats // read from the AEC on the media goroutine, once a second
}

func newEchoStage(timeline *refTimeline, offset time.Duration) (*echoStage, error) {
	aec, err := newEchoCanceller(refRate, opusChannels, 1)
	if err != nil {
		return nil, err
	}
	return &echoStage{aec: aec, timeline: timeline, offsetNs: int64(offset),
		ref: make([]float32, refRate/100), block: refRate / 100}, nil
}

// Process cleans frame (a whole number of 10 ms blocks) that starts at pts.
func (e *echoStage) Process(frame []float32, pts time.Duration) {
	blockSamples := e.block * opusChannels
	for off := 0; off+blockSamples <= len(frame); off += blockSamples {
		at := int64(pts) + int64(time.Duration(off/opusChannels)*time.Second/refRate) - e.offsetNs
		if e.timeline.Read(samplePos(at), e.ref) {
			e.mu.Lock()
			e.lastActive = time.Now()
			e.mu.Unlock()
		}
		e.aec.Render(e.ref)
		e.aec.Capture(frame[off : off+blockSamples])
		if e.blocks++; e.blocks%100 == 0 {
			st := e.aec.Stats()
			e.mu.Lock()
			e.last = st
			e.mu.Unlock()
		}
	}
}

// Report returns the stats event fields, or nil before any reference arrived.
func (e *echoStage) Report() map[string]any {
	if e.timeline.Packets() == 0 {
		return map[string]any{"reference": false}
	}
	e.mu.Lock()
	s := e.last
	active := time.Since(e.lastActive) < 5*time.Second
	e.mu.Unlock()
	out := map[string]any{"reference": true, "active": active}
	if s.HasDelay {
		out["delay_ms"] = s.DelayMs
	}
	if s.HasERLE {
		out["erle_db"] = math.Round(s.ERLE*10) / 10
	}
	if s.HasERL {
		out["erl_db"] = math.Round(s.ERL*10) / 10
	}
	return out
}

func (e *echoStage) Close() { e.aec.Close() }
