//go:build !noaec

package main

import (
	"math"
	"math/rand"
	"net"
	"testing"
	"time"
)

// speechLike is band-limited noise switched on and off like talk (syllables and pauses).
func speechLike(rng *rand.Rand, n int) []float32 {
	out := make([]float32, n)
	var lp1, lp2 float64
	for i := range out {
		x := rng.NormFloat64()
		lp1 += 0.25 * (x - lp1)
		lp2 += 0.25 * (lp1 - lp2)
		t := float64(i) / refRate
		env := 0.5 + 0.5*math.Sin(2*math.Pi*3.5*t) // ~3.5 syllables/s
		if math.Mod(t, 2.2) > 1.7 {                // pauses between phrases
			env = 0
		}
		out[i] = float32(0.6 * lp2 * env)
	}
	return out
}

// hallEcho is what the hall feed hears of ref: delayed, quieter, with a reverberant tail.
func hallEcho(ref []float32, delay time.Duration, gain float64) []float32 {
	d := int(delay.Seconds() * refRate)
	tail := make([]float64, refRate/8) // 125 ms tail, decaying ~ 60 dB
	rng := rand.New(rand.NewSource(7))
	for i := range tail {
		tail[i] = rng.NormFloat64() * math.Exp(-float64(i)/float64(len(tail))*6.9) * 0.08
	}
	tail[0] = 1
	out := make([]float32, len(ref))
	for i := range out {
		var acc float64
		for k := 0; k < len(tail); k += 4 { // sparse tail keeps the test fast
			j := i - d - k
			if j < 0 {
				break
			}
			acc += float64(ref[j]) * tail[k]
		}
		out[i] = float32(gain * acc)
	}
	return out
}

func power(s []float32) float64 {
	var p float64
	for _, v := range s {
		p += float64(v) * float64(v)
	}
	return p / float64(max(1, len(s)))
}

func db(ratio float64) float64 { return 10 * math.Log10(ratio) }

// runStage feeds capture (mono, duplicated to stereo) through an echoStage whose
// timeline holds ref stamped at `refAt`, the capture stamped at `capAt`, and
// returns the left channel of the cleaned program.
func runStage(t *testing.T, ref, capture []float32, refAt, capAt time.Duration, offset time.Duration) []float32 {
	t.Helper()
	tl := newRefTimeline(refTimelineSecs)
	stage, err := newEchoStage(tl, offset)
	if err != nil {
		t.Fatal(err)
	}
	defer stage.Close()
	out := make([]float32, 0, len(capture))
	frame := make([]float32, opusFrame*opusChannels)
	written := 0
	for start := 0; start+opusFrame <= len(capture); start += opusFrame {
		// The reference arrives in real time, a little ahead of the program.
		if end := min(len(ref), start+opusFrame+refRate/10); end > written {
			tl.Write(int64(refAt)+int64(time.Duration(written)*time.Second/refRate), ref[written:end])
			written = end
		}
		for i := 0; i < opusFrame; i++ {
			frame[2*i], frame[2*i+1] = capture[start+i], capture[start+i]
		}
		stage.Process(frame, capAt+time.Duration(start)*time.Second/refRate)
		for i := 0; i < opusFrame; i++ {
			out = append(out, frame[2*i])
		}
	}
	return out
}

func TestEchoStageRemovesHallEcho(t *testing.T) {
	rng := rand.New(rand.NewSource(1))
	n := 12 * refRate
	ref := speechLike(rng, n)
	base := 5 * time.Second // libobs clock at the first sample
	for _, delay := range []time.Duration{20 * time.Millisecond, 120 * time.Millisecond, 250 * time.Millisecond} {
		echo := hallEcho(ref, delay, 0.7)
		out := runStage(t, ref, echo, base, base, 0)
		tailIn, tailOut := echo[8*refRate:], out[8*refRate:]
		reduction := db(power(tailIn) / math.Max(power(tailOut), 1e-12))
		t.Logf("acoustic delay %v: echo reduced by %.1f dB", delay, reduction)
		if reduction < 20 {
			t.Errorf("acoustic delay %v: echo reduced by only %.1f dB, want >= 20", delay, reduction)
		}
	}
}

func TestEchoStageKeepsTheHallsOwnSound(t *testing.T) {
	rng := rand.New(rand.NewSource(2))
	n := 12 * refRate
	ref := speechLike(rng, n)
	echo := hallEcho(ref, 80*time.Millisecond, 0.7)
	// The hall's own speaker talks in the remote's pauses (a demonstration).
	// Shifted by 1 s, its phrases fall into the remote's pauses.
	hall := speechLike(rand.New(rand.NewSource(3)), n+refRate)[refRate:]
	capture := make([]float32, n)
	refQuiet := make([]bool, n)
	for i := range capture {
		ti := math.Mod(float64(i)/refRate, 2.2)
		refQuiet[i] = ti > 1.75 && ti < 2.15 // inside the remote's pauses (and the echo tail is gone)
		if !refQuiet[i] {
			hall[i] = 0
		}
		capture[i] = echo[i] + hall[i]
	}
	base := 5 * time.Second
	out := runStage(t, ref, capture, base, base, 0)
	var in, kept []float32
	for i := 6 * refRate; i < len(out); i++ {
		if refQuiet[i] && hall[i] != 0 {
			in, kept = append(in, hall[i]), append(kept, out[i])
		}
	}
	if len(in) < refRate {
		t.Fatalf("test signal has only %d samples of hall speech", len(in))
	}
	loss := db(power(in) / power(kept))
	t.Logf("hall speech while the remote is silent: %.1f dB loss", loss)
	if math.Abs(loss) > 3 {
		t.Errorf("hall speech changed by %.1f dB, want within 3 dB", loss)
	}
}

// voice: a harmonic source at f0 with vibrato, shaped by two resonances, syllabic envelope.
func voice(seed int64, f0, f1, f2 float64, n int, phase float64) []float32 {
	rng := rand.New(rand.NewSource(seed))
	out := make([]float32, n)
	var ph float64
	// simple 2-pole resonators
	res := func(f, bw float64) (a1, a2 float64) {
		r := math.Exp(-math.Pi * bw / refRate)
		return 2 * r * math.Cos(2*math.Pi*f/refRate), -r * r
	}
	a1, a2 := res(f1, 120)
	b1, b2 := res(f2, 200)
	var y1, y2, z1, z2 float64
	for i := range out {
		t := float64(i)/refRate + phase
		f := f0 * (1 + 0.05*math.Sin(2*math.Pi*0.7*t) + 0.01*rng.NormFloat64())
		ph += 2 * math.Pi * f / refRate
		src := 0.0
		for h := 1; h <= 12; h++ {
			src += math.Sin(float64(h)*ph) / float64(h)
		}
		src += 0.05 * rng.NormFloat64()
		y := src + a1*y1 + a2*y2
		y2, y1 = y1, y
		z := y + b1*z1 + b2*z2
		z2, z1 = z1, z
		env := math.Max(0, math.Sin(2*math.Pi*2.7*t))
		if math.Mod(t, 2.6) > 2.0 {
			env = 0
		}
		out[i] = float32(z * env)
	}
	k := float32(0.1 / math.Sqrt(power(out))) // speech at about -20 dBFS rms
	for i := range out {
		out[i] *= k
	}
	return out
}

func TestEchoStageDoubleTalkKeepsMostOfTheHall(t *testing.T) {
	// A demonstration with one person in the hall and one at home: the remote
	// talks alone for 4 s, then both talk at once. The hall's voice must still
	// come through (AEC3 ducks it a little) while the remote's echo goes down.
	n := 14 * refRate
	ref := voice(1, 115, 700, 1200, n, 0)
	hall := voice(2, 210, 500, 1800, n, 0.37)
	for _, g := range []float64{0.05, 0.2, 0.7} { // from microphone leakage to no mix-minus
		echo := hallEcho(ref, 80*time.Millisecond, g)
		capture := make([]float32, n)
		for i := range capture {
			capture[i] = echo[i]
			if i >= 4*refRate {
				capture[i] += hall[i]
			}
		}
		out := runStage(t, ref, capture, 5*time.Second, 5*time.Second, 0)
		// What is left of each, by correlation with the clean signals.
		var hh, ho, ee, eo float64
		for i := 8 * refRate; i < n; i++ {
			h, e := float64(hall[i]), float64(echo[i])
			hh, ho = hh+h*h, ho+h*float64(out[i])
			ee, eo = ee+e*e, eo+e*float64(out[i])
		}
		hallLoss := db(hh / math.Max(ho, 1e-12))
		echoLoss := db(ee / math.Max(math.Abs(eo), 1e-12))
		t.Logf("echo gain %.2f, double talk: hall voice -%.1f dB, echo -%.1f dB", g, hallLoss, echoLoss)
		if hallLoss > 8 {
			t.Errorf("echo gain %.2f: hall voice reduced by %.1f dB during double talk, want <= 8", g, hallLoss)
		}
		if echoLoss < 10 {
			t.Errorf("echo gain %.2f: echo reduced by only %.1f dB during double talk, want >= 10", g, echoLoss)
		}
	}
}

func TestEchoStageIsTransparentWithoutReference(t *testing.T) {
	music := speechLike(rand.New(rand.NewSource(4)), 6*refRate)
	out := runStage(t, nil, music, 5*time.Second, 5*time.Second, 0)
	loss := db(power(music[2*refRate:]) / power(out[2*refRate:]))
	if math.Abs(loss) > 0.5 {
		t.Errorf("program changed by %.2f dB with no reference, want ~0", loss)
	}
}

func TestEchoStageHonoursTheHallFeedOffset(t *testing.T) {
	// The hall feed is delayed in libobs (sync offset) by 400 ms: its sound is
	// stamped 400 ms after it was heard. Without --echo-delay-ms the reference
	// would be 400 ms too early for AEC3 to find; with it the echo goes.
	rng := rand.New(rand.NewSource(5))
	n := 12 * refRate
	ref := speechLike(rng, n)
	echo := hallEcho(ref, 60*time.Millisecond, 0.7)
	base := 5 * time.Second
	offset := 400 * time.Millisecond
	out := runStage(t, ref, echo, base, base+offset, offset)
	reduction := db(power(echo[8*refRate:]) / math.Max(power(out[8*refRate:]), 1e-12))
	t.Logf("with a 400 ms hall-feed offset: echo reduced by %.1f dB", reduction)
	if reduction < 20 {
		t.Errorf("echo reduced by only %.1f dB with the offset applied", reduction)
	}
}

func TestRefTimelineReadsByPositionAndSilenceForGaps(t *testing.T) {
	tl := newRefTimeline(1)
	at := int64(3 * time.Second)
	tl.Write(at, []float32{1, 2, 3})
	out := make([]float32, 5)
	tl.Read(samplePos(at)-1, out)
	want := []float32{0, 1, 2, 3, 0}
	for i := range want {
		if out[i] != want[i] {
			t.Fatalf("read %v, want %v", out, want)
		}
	}
	// A position a whole ring later must not alias to the old samples.
	tl.Read(samplePos(at)+int64(refRate), out[:3])
	if out[0] != 0 || out[1] != 0 {
		t.Fatalf("aliased read %v", out[:3])
	}
}

func TestSampleClockFollowsDriftOneSampleAtATime(t *testing.T) {
	// A device clock 100 ppm fast: in 60 s its samples are 6 ms ahead of their count.
	var c sampleClock
	now := int64(time.Hour)
	var last int64
	for k := 0; k < 6000; k++ { // 10 ms blocks
		elapsed := time.Duration(k*480) * time.Second / refRate
		clock := now + int64(float64(elapsed)*(1-100e-6)) // the system clock sees them sooner
		last = c.Stamp(clock+int64((k%5-2)*int(300*time.Microsecond)), 480)
		_ = last
	}
	truth := now + int64(float64(time.Duration(5999*480)*time.Second/refRate)*(1-100e-6))
	if diff := time.Duration(absNs(last - truth)); diff > 2*refDeadband {
		t.Fatalf("after 60 s of drift the stamps are %v off the clock", diff)
	}
	if c.shifted < 200 || c.shifted > 400 {
		t.Fatalf("%d one-sample corrections, want about 288 (6 ms)", c.shifted)
	}
}

func TestRefSenderKeepsAContinuousTimelineAndReanchors(t *testing.T) {
	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	tl := newRefTimeline(refTimelineSecs)
	go tl.Listen(conn)
	s, err := newRefSender(conn.LocalAddr().String(), 2)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	block := make([]float32, 480*2) // 10 ms stereo
	now := int64(10 * time.Second)
	for k := 0; k < 50; k++ {
		for i := 0; i < 480; i++ {
			v := float32(k*480+i+1) / 1e6
			block[2*i], block[2*i+1] = v, v
		}
		// Callback jitter of a couple of ms must not break continuity.
		jitter := int64(((k+1)%3 - 1) * 2 * int(time.Millisecond)) // 0, +2, -2 ms, ...
		s.Send(block, now+int64(time.Duration(k*480)*time.Second/refRate)+jitter)
	}
	deadline := time.Now().Add(2 * time.Second)
	for tl.Packets() < 50 && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	out := make([]float32, 50*480)
	tl.Read(samplePos(now), out)
	for i, v := range out {
		if want := float32(i+1) / 1e6; v != want {
			t.Fatalf("sample %d = %g, want %g (timeline not continuous)", i, v, want)
		}
	}
	// A jump far beyond the re-anchor threshold moves the timeline to the clock.
	later := now + int64(time.Minute)
	block[0], block[1] = 9, 9
	s.Send(block, later)
	for tl.Packets() < 51 && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	one := make([]float32, 1)
	tl.Read(samplePos(later), one)
	if one[0] != 9 {
		t.Fatalf("after a clock jump the sample is %g, want 9", one[0])
	}
}

func TestEchoClockAfterLongUptime(t *testing.T) {
	at := 7*24*time.Hour + 10*time.Millisecond
	want := int64(7*24*3600*refRate + 480)
	if got := samplePos(int64(at)); got != want {
		t.Fatalf("reference position after one week: got %d, want %d", got, want)
	}
}

func TestReferenceStaysOnLoopback(t *testing.T) {
	for _, address := range []string{"192.0.2.1:47200", ":47200", "127.0.0.1:0"} {
		if sender, err := newRefSender(address, 2); err == nil {
			sender.Close()
			t.Errorf("accepted invalid reference endpoint %q", address)
		}
	}
}
