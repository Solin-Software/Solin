package main

import (
	"fmt"
	"log"
	"net"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
)

// Each labeled camera feeds a fixed local RTP stream. Keep sequence numbers,
// timestamps and SSRC continuous across handovers for the sidecar decoder.

const (
	maxVideoSlots   = 4
	slotPayloadType = 96
	slotGap         = 2 * time.Second  // a pause this long restarts the keyframe burst
	slotRefresh     = 10 * time.Second // keyframe interval once a slot is running
	slotTSStep      = 3000             // 90 kHz timestamp step across a hand-over (~33 ms)
)

// slotKeyframeBurst is when keyframes are requested after a slot starts or
// resumes. libobs' ffmpeg_source drops the first keyframe after it opens, so
// one request is not enough.
var slotKeyframeBurst = []time.Duration{0, 500 * time.Millisecond, 1500 * time.Millisecond, 4 * time.Second}

func parseVideoPorts(s string) ([]int, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil, nil
	}
	var ports []int
	for _, part := range strings.Split(s, ",") {
		port, err := strconv.Atoi(strings.TrimSpace(part))
		if err != nil || port <= 0 || port > 65535 || len(ports) >= maxVideoSlots || slices.Contains(ports, port) {
			return nil, fmt.Errorf("bad video port %q", part)
		}
		ports = append(ports, port)
	}
	return ports, nil
}

// slotRewriter maps the RTP packets of successive senders onto one continuous
// stream.
type slotRewriter struct {
	ssrc     uint32
	owner    string
	seqOff   uint16
	tsOff    uint32
	lastSeq  uint16
	lastTS   uint32
	anything bool
}

// rewrite rewrites p in place for the slot's stream; owner identifies the
// sender, and a new owner continues the stream where the last one stopped.
func (w *slotRewriter) rewrite(owner string, p *rtp.Packet) {
	if owner != w.owner {
		w.owner = owner
		if w.anything {
			w.seqOff = w.lastSeq + 1 - p.SequenceNumber
			w.tsOff = w.lastTS + slotTSStep - p.Timestamp
		} else {
			w.seqOff, w.tsOff = 0, 0
		}
	}
	p.SequenceNumber += w.seqOff
	p.Timestamp += w.tsOff
	p.SSRC = w.ssrc
	p.PayloadType = slotPayloadType
	if !w.anything || int16(p.SequenceNumber-w.lastSeq) > 0 {
		w.lastSeq, w.lastTS = p.SequenceNumber, p.Timestamp
	}
	w.anything = true
}

type videoSlot struct {
	index   int // one-based
	port    int
	conn    *net.UDPConn
	events  *emitter
	mu      sync.Mutex
	holder  *downStream
	started bool
	rw      slotRewriter
}

func (s *videoSlot) emit(state string) {
	s.events.emit(map[string]any{"event": "video", "slot": s.index, "id": s.holder.id,
		"source": s.holder.source, "user": s.holder.user, "state": state})
}

// Serialize the write with release so a retired track cannot leak a packet
// or a late started event into the next preview.
func (s *videoSlot) write(holder *downStream, p *rtp.Packet) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.holder != holder || len(p.Payload) == 0 {
		return nil
	}
	s.rw.rewrite(holder.id, p)
	buf, err := p.Marshal()
	if err != nil {
		return err
	}
	if _, err := s.conn.Write(buf); err != nil {
		return err
	}
	if !s.started {
		s.started = true
		s.emit("started")
	}
	return nil
}

func (s *videoSlot) release(holder *downStream) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.holder != holder {
		return
	}
	if s.started {
		s.emit("stopped")
	}
	s.holder, s.started = nil, false
}

type videoSlots struct {
	slots []*videoSlot
}

func newVideoSlots(ports []int, events *emitter) (*videoSlots, error) {
	v := &videoSlots{}
	for i, port := range ports {
		conn, err := net.DialUDP("udp", nil, &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: port})
		if err != nil {
			v.close()
			return nil, fmt.Errorf("video slot %d: %w", i+1, err)
		}
		v.slots = append(v.slots, &videoSlot{
			index: i + 1, port: port, conn: conn, events: events,
			rw: slotRewriter{ssrc: 0x5011a000 + uint32(i+1)},
		})
	}
	return v, nil
}

func (v *videoSlots) close() {
	for _, s := range v.slots {
		s.conn.Close()
	}
}

// A label selects exactly one destination. Never redirect an occupied,
// unknown or unavailable slot to another participant's preview.
func (v *videoSlots) acquire(stream *downStream) *videoSlot {
	label, ok := strings.CutPrefix(stream.label, "participant-")
	if !ok || len(label) != 1 || stream.source == "" || stream.id == "" {
		return nil
	}
	n, err := strconv.Atoi(label)
	if err != nil || n < 1 || n > len(v.slots) {
		return nil
	}
	slot := v.slots[n-1]
	slot.mu.Lock()
	defer slot.mu.Unlock()
	if slot.holder != nil {
		return nil
	}
	slot.holder = stream
	return slot
}

// forwardVideo copies one participant's video track into a slot until the
// track ends, asking the sender for keyframes when the slot starts, after a
// pause, and every slotRefresh (a libobs source that reopens needs one).
func (s *downStream) forwardVideo(t *webrtc.TrackRemote) {
	slots := s.r.video
	if slots == nil {
		return
	}
	mime := t.Codec().MimeType
	if !strings.EqualFold(mime, webrtc.MimeTypeH264) {
		log.Printf("stream %s from %q: video %s not forwarded (H.264 only)", s.id, s.user, mime)
		return
	}
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		return
	}
	slot := slots.acquire(s)
	if slot != nil {
		s.slot = slot
	}
	s.mu.Unlock()
	if slot == nil {
		log.Printf("stream %s from %q: video slot unavailable", s.id, s.user)
		return
	}
	log.Printf("stream %s from %q: video to slot %d (udp %d)", s.id, s.user, slot.index, slot.port)
	defer slot.release(s)

	media := uint32(t.SSRC())
	keyframe := func() {
		_ = s.pc.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: media}})
	}
	done := make(chan struct{})
	defer close(done)
	burst := make(chan struct{}, 1)
	go func() {
		var timers []*time.Timer
		stopTimers := func() {
			for _, tm := range timers {
				tm.Stop()
			}
			timers = timers[:0]
		}
		defer stopTimers()
		refresh := time.NewTicker(slotRefresh)
		defer refresh.Stop()
		for {
			select {
			case <-done:
				return
			case <-burst:
				stopTimers()
				for _, d := range slotKeyframeBurst {
					timers = append(timers, time.AfterFunc(d, keyframe))
				}
			case <-refresh.C:
				keyframe()
			}
		}
	}()
	startBurst := func() {
		select {
		case burst <- struct{}{}:
		default:
		}
	}
	startBurst()

	var last time.Time
	var writeErrors int
	for {
		p, _, err := t.ReadRTP()
		if err != nil {
			return
		}
		now := time.Now()
		if !last.IsZero() && now.Sub(last) > slotGap {
			startBurst()
		}
		last = now
		if err := slot.write(s, p); err != nil {
			// Nothing listening yet (ICMP port unreachable on loopback) is normal.
			writeErrors++
			if writeErrors == 1 {
				log.Printf("video slot %d: %v", slot.index, err)
			}
		}
	}
}
