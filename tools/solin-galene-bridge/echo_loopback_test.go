//go:build !noaec

package main

import (
	"math"
	"net"
	"os"
	"sync"
	"testing"
	"time"
	"unsafe"

	"github.com/gen2brain/malgo"
)

// TestEchoLoopbackOnRealDevices plays a voice through `receive`'s real player (with
// its echo reference) on a playback device and records it back from a capture
// device that hears that output (a loopback: e.g. a PipeWire null sink and its
// monitor), stamped like libobs stamps captured audio. The echo stage must find the
// device delay on its own and remove the voice.
//
//	pactl load-module module-null-sink sink_name=solin_aec_test
//	SOLIN_AEC_PLAYBACK=solin_aec_test SOLIN_AEC_CAPTURE=solin_aec_test.monitor \
//	  go test -tags nolibopusfile -run Loopback -v .
func TestEchoLoopbackOnRealDevices(t *testing.T) {
	playback, capture := os.Getenv("SOLIN_AEC_PLAYBACK"), os.Getenv("SOLIN_AEC_CAPTURE")
	if playback == "" || capture == "" {
		t.Skip("set SOLIN_AEC_PLAYBACK and SOLIN_AEC_CAPTURE to a playback device and a capture device that hears it")
	}

	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	timeline := newRefTimeline(refTimelineSecs)
	go timeline.Listen(conn)
	stage, err := newEchoStage(timeline, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer stage.Close()

	// The remote voice, through receive's own mixer and player.
	const seconds = 12
	speech := voice(1, 120, 700, 1300, seconds*refRate, 0)
	mix := NewMixer(2, 40*48, 400*48)
	in := mix.NewInput(1)
	ref, err := newRefSender(conn.LocalAddr().String(), 2)
	if err != nil {
		t.Fatal(err)
	}
	defer ref.Close()
	pl, err := openPlayer(playbackID(t, playback), 2, 10, 3, mix, ref)
	if err != nil {
		t.Fatal(err)
	}
	defer pl.close()

	// The hall feed: the capture device, stamped with the time its first sample was heard.
	var mu sync.Mutex
	var captured, cleaned []float32
	framer := NewPCMFramer(opusRate, opusChannels, opusFrame)
	ctx, err := newAudioContext()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = ctx.Uninit(); ctx.Free() }()
	infos, err := ctx.Devices(malgo.Capture)
	if err != nil {
		t.Fatal(err)
	}
	id, _, err := findDevice(infos, deviceIDByName(t, infos, capture))
	if err != nil {
		t.Fatal(err)
	}
	cfg := malgo.DefaultDeviceConfig(malgo.Capture)
	cfg.Capture.Format = malgo.FormatF32
	cfg.Capture.Channels = 2
	cfg.SampleRate = opusRate
	cfg.PeriodSizeInMilliseconds = 10
	if id != nil {
		ptr := id.Pointer()
		defer freeC(ptr)
		cfg.Capture.DeviceID = ptr
	}
	var stamps sampleClock // libobs stamps its sources the same smooth way
	onData := func(_, input []byte, frames uint32) {
		now := monoNow()
		n := int(frames) * 2
		pcm := make([]float32, n)
		copy(pcm, unsafe.Slice((*float32)(unsafe.Pointer(&input[0])), n))
		pts := time.Duration(stamps.Stamp(now-int64(time.Duration(frames)*time.Second/opusRate), int(frames)))
		mu.Lock()
		framer.Push(pcm, pts, func(frame []float32, pts time.Duration) {
			for i := 0; i < len(frame); i += 2 {
				captured = append(captured, frame[i])
			}
			stage.Process(frame, pts)
			for i := 0; i < len(frame); i += 2 {
				cleaned = append(cleaned, frame[i])
			}
		})
		mu.Unlock()
	}
	dev, err := malgo.InitDevice(ctx.Context, cfg, malgo.DeviceCallbacks{Data: onData})
	if err != nil {
		t.Fatal(err)
	}
	defer dev.Uninit()
	if err := dev.Start(); err != nil {
		t.Fatal(err)
	}

	// Feed the voice in real time, 20 ms at a time, like decoded network audio.
	stereo := make([]float32, 2*960)
	start := time.Now()
	for off := 0; off+960 <= len(speech); off += 960 {
		for i := 0; i < 960; i++ {
			stereo[2*i], stereo[2*i+1] = speech[off+i], speech[off+i]
		}
		in.Write(stereo)
		time.Sleep(time.Until(start.Add(time.Duration(off+960) * time.Second / refRate)))
	}
	time.Sleep(300 * time.Millisecond)
	_ = dev.Stop()

	mu.Lock()
	defer mu.Unlock()
	if len(captured) < 8*refRate {
		t.Fatalf("captured only %d samples", len(captured))
	}
	from := len(captured) - 4*refRate // the last 4 s, after convergence
	inPower, outPower := power(captured[from:]), power(cleaned[from:])
	if inPower < 1e-6 {
		t.Fatalf("the capture device did not hear the playback (power %g)", inPower)
	}
	reduction := db(inPower / math.Max(outPower, 1e-12))
	st := stage.Report()
	t.Logf("loopback: echo reduced by %.1f dB; AEC3 %v", reduction, st)
	if reduction < 20 {
		t.Errorf("echo reduced by only %.1f dB on real devices, want >= 20", reduction)
	}
}

func playbackID(t *testing.T, name string) string {
	t.Helper()
	ctx, err := newAudioContext()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = ctx.Uninit(); ctx.Free() }()
	infos, err := playbackDevices(ctx)
	if err != nil {
		t.Fatal(err)
	}
	return deviceIDByName(t, infos, name)
}

// deviceIDByName finds a device by id, name, or (PulseAudio/PipeWire) sink/source name.
func deviceIDByName(t *testing.T, infos []malgo.DeviceInfo, name string) string {
	t.Helper()
	for _, d := range infos {
		if d.ID.String() == name || d.Name() == name || string(trimNul(d.ID[:])) == name {
			return d.ID.String()
		}
	}
	t.Fatalf("no audio device %q", name)
	return ""
}

func trimNul(b []byte) []byte {
	for i, c := range b {
		if c == 0 {
			return b[:i]
		}
	}
	return b
}
