package main

// End-to-end smoke test against a real Galene. Skipped unless
// SOLIN_BRIDGE_SMOKE=1. It needs the galene binary (SOLIN_GALENE, or
// build/runtime/room/galene in the repository), ffmpeg with
// libx264 on PATH, and a working default playback device.
//
//	SOLIN_BRIDGE_SMOKE=1 go test -tags nolibopusfile -run Smoke -v ./...

import (
	"bufio"
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/gorilla/websocket"
	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
	"gopkg.in/hraban/opus.v2"
)

const smokeGroup = "smoke-hall"

func b64url(b []byte) string { return base64.RawURLEncoding.EncodeToString(b) }

// signToken makes a Galene HS256 join token, like solin.core.hosted_meeting.tokens.
func signToken(key []byte, user, audience string, perms []string, ttl time.Duration) string {
	if perms == nil {
		perms = []string{}
	}
	now := time.Now().Unix()
	header, _ := json.Marshal(map[string]string{"alg": "HS256", "typ": "JWT"})
	claims, _ := json.Marshal(map[string]any{
		"sub": user, "aud": audience, "permissions": perms,
		"iat": now, "exp": now + int64(ttl/time.Second),
	})
	input := b64url(header) + "." + b64url(claims)
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte(input))
	return input + "." + b64url(mac.Sum(nil))
}

func freePort(t *testing.T) int {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	return l.Addr().(*net.TCPAddr).Port
}

func smokeHelper(t *testing.T, env, name string) string {
	t.Helper()
	path := os.Getenv(env)
	if path == "" {
		if runtime.GOOS == "windows" {
			name += ".exe"
		}
		path = filepath.Join("..", "..", "build", "runtime", "room", name)
	}
	path, err := filepath.Abs(path)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(path); err != nil {
		t.Fatal(err)
	}
	return path
}

type galeneProc struct {
	t    *testing.T
	bin  string
	root string
	port int
	cmd  *exec.Cmd
	log  *lockedBuffer
}

func (g *galeneProc) start() {
	g.t.Helper()
	g.cmd = exec.Command(g.bin, "-insecure", "-http", fmt.Sprintf("127.0.0.1:%d", g.port), "-turn", "",
		"-data", filepath.Join(g.root, "data"), "-groups", filepath.Join(g.root, "groups"),
		"-static", filepath.Join(g.root, "static"))
	g.cmd.Stdout, g.cmd.Stderr = g.log, g.log
	if err := g.cmd.Start(); err != nil {
		g.t.Fatal(err)
	}
	deadline := time.Now().Add(10 * time.Second)
	for time.Now().Before(deadline) {
		resp, err := http.Get(fmt.Sprintf("http://127.0.0.1:%d/group/%s/.status", g.port, smokeGroup))
		if err == nil {
			resp.Body.Close()
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	g.t.Fatal("galene did not start")
}

func (g *galeneProc) stop() {
	if g.cmd == nil {
		return
	}
	if err := g.cmd.Process.Signal(syscall.SIGTERM); err != nil {
		g.cmd.Process.Kill()
	}
	done := make(chan struct{})
	go func() { g.cmd.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		g.cmd.Process.Kill()
		<-done
	}
	g.cmd = nil
}

type lockedBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (l *lockedBuffer) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.Write(p)
}

func (l *lockedBuffer) String() string {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.b.String()
}

// bridgeProc is a running solin-galene-bridge with its JSON events.
type bridgeProc struct {
	name   string
	cmd    *exec.Cmd
	stdin  io.WriteCloser
	stderr *lockedBuffer
	events chan map[string]any
	exited chan struct{}
	code   int
}

func startBridge(t *testing.T, bin, name string, args ...string) *bridgeProc {
	t.Helper()
	b := &bridgeProc{name: name, stderr: &lockedBuffer{}, events: make(chan map[string]any, 256), exited: make(chan struct{})}
	b.cmd = exec.Command(bin, args...)
	b.cmd.Stderr = b.stderr
	var err error
	if b.stdin, err = b.cmd.StdinPipe(); err != nil {
		t.Fatal(err)
	}
	stdout, err := b.cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := b.cmd.Start(); err != nil {
		t.Fatal(err)
	}
	go func() {
		sc := bufio.NewScanner(stdout)
		for sc.Scan() {
			var ev map[string]any
			if json.Unmarshal(sc.Bytes(), &ev) == nil {
				select {
				case b.events <- ev:
				default:
				}
			}
		}
		b.cmd.Wait()
		b.code = b.cmd.ProcessState.ExitCode()
		close(b.exited)
	}()
	t.Cleanup(func() {
		select {
		case <-b.exited:
		default:
			b.cmd.Process.Kill()
			<-b.exited
		}
		if t.Failed() || testing.Verbose() {
			t.Logf("--- %s stderr ---\n%s", b.name, b.stderr.String())
		}
	})
	return b
}

// waitEvent waits for an event matching all key/values, skipping others.
func (b *bridgeProc) waitEvent(t *testing.T, timeout time.Duration, kv ...string) map[string]any {
	t.Helper()
	deadline := time.After(timeout)
	for {
		select {
		case ev := <-b.events:
			match := true
			for i := 0; i+1 < len(kv); i += 2 {
				if fmt.Sprint(ev[kv[i]]) != kv[i+1] {
					match = false
				}
			}
			if match {
				return ev
			}
		case <-b.exited:
			t.Fatalf("%s exited (code %d) while waiting for %v", b.name, b.code, kv)
		case <-deadline:
			t.Fatalf("%s: no event %v within %v", b.name, kv, timeout)
		}
	}
}

func (b *bridgeProc) waitExit(t *testing.T, timeout time.Duration) int {
	t.Helper()
	select {
	case <-b.exited:
		return b.code
	case <-time.After(timeout):
		t.Fatalf("%s did not exit within %v", b.name, timeout)
		return -1
	}
}

// splitAccessUnits cuts an Annex-B stream at access unit delimiters (NAL 9).
func splitAccessUnits(stream []byte) [][]byte {
	var starts []int
	for i := 0; i+4 < len(stream); i++ {
		if stream[i] == 0 && stream[i+1] == 0 && stream[i+2] == 0 && stream[i+3] == 1 && stream[i+4]&0x1f == 9 {
			starts = append(starts, i)
		}
	}
	var aus [][]byte
	for i, s := range starts {
		end := len(stream)
		if i+1 < len(starts) {
			end = starts[i+1]
		}
		aus = append(aus, stream[s:end])
	}
	return aus
}

// feed writes framed media to w in real time until ctx ends or w fails:
// H.264 access units at 30 fps (looped) when aus is not nil, and 440 Hz
// stereo PCM in 1024-frame chunks like libobs.
func feed(ctx context.Context, w io.WriteCloser, aus [][]byte) {
	defer w.Close()
	start := time.Now()
	var vIdx, aFrames int
	const chunk = 1024
	tick := time.NewTicker(5 * time.Millisecond)
	defer tick.Stop()
	var buf []byte
	for {
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
		now := time.Since(start)
		buf = buf[:0]
		for aus != nil && time.Duration(vIdx)*time.Second/30 <= now {
			buf = AppendFrame(buf, kindH264, time.Duration(vIdx)*time.Second/30, aus[vIdx%len(aus)])
			vIdx++
		}
		for time.Duration(aFrames)*time.Second/48000 <= now {
			pcm := make([]byte, chunk*2*4)
			for i := 0; i < chunk; i++ {
				v := float32(0.3 * math.Sin(2*math.Pi*440*float64(aFrames+i)/48000))
				bits := math.Float32bits(v)
				for c := 0; c < 2; c++ {
					o := (i*2 + c) * 4
					pcm[o], pcm[o+1], pcm[o+2], pcm[o+3] = byte(bits), byte(bits>>8), byte(bits>>16), byte(bits>>24)
				}
			}
			buf = AppendFrame(buf, kindPCM, time.Duration(aFrames)*time.Second/48000, pcm)
			aFrames += chunk
		}
		if len(buf) > 0 {
			if _, err := w.Write(buf); err != nil {
				return
			}
		}
	}
}

// observer joins the group like a browser and counts what it receives.
type observer struct {
	videoPackets, audioPackets atomic.Int64
	audioRMS                   atomic.Uint64 // float64 bits, RMS of the latest decoded frame
	users                      sync.Map
}

func runObserver(ctx context.Context, t *testing.T, wsURL, token string) *observer {
	ob := &observer{}
	ws, _, err := websocket.DefaultDialer.DialContext(ctx, wsURL, nil)
	if err != nil {
		t.Fatalf("observer: %v", err)
	}
	var mu sync.Mutex
	send := func(v any) { mu.Lock(); defer mu.Unlock(); ws.WriteJSON(v) }
	send(map[string]any{"type": "handshake", "version": []string{"2"}, "id": "observer"})
	send(map[string]any{"type": "join", "kind": "join", "group": smokeGroup, "token": token})
	pcs := map[string]*webrtc.PeerConnection{}
	go func() { <-ctx.Done(); ws.Close() }()
	go func() {
		defer func() {
			for _, pc := range pcs {
				pc.Close()
			}
		}()
		for {
			var m galeneMessage
			if err := ws.ReadJSON(&m); err != nil {
				return
			}
			switch m.Type {
			case "ping":
				send(map[string]any{"type": "pong"})
			case "joined":
				if m.Kind == "join" {
					send(map[string]any{"type": "request", "request": map[string][]string{"": {"audio", "video"}}})
				}
			case "offer":
				ob.users.Store(m.username(), true)
				pc, err := webrtc.NewAPI(webrtc.WithSettingEngine(settingEngine(wsURL))).NewPeerConnection(webrtc.Configuration{})
				if err != nil {
					continue
				}
				pcs[m.ID] = pc
				pc.OnTrack(func(tr *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
					var dec *opus.Decoder
					if tr.Kind() == webrtc.RTPCodecTypeAudio {
						dec, _ = opus.NewDecoder(48000, 2)
					}
					pcm := make([]float32, 5760*2)
					for {
						p, _, err := tr.ReadRTP()
						if err != nil {
							return
						}
						if dec == nil {
							ob.videoPackets.Add(1)
							continue
						}
						ob.audioPackets.Add(1)
						if n, err := dec.DecodeFloat32(p.Payload, pcm); err == nil && n > 0 {
							var sum float64
							for _, v := range pcm[:2*n] {
								sum += float64(v) * float64(v)
							}
							ob.audioRMS.Store(math.Float64bits(math.Sqrt(sum / float64(2*n))))
						}
					}
				})
				pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: m.SDP})
				ans, _ := pc.CreateAnswer(nil)
				gathered := webrtc.GatheringCompletePromise(pc)
				pc.SetLocalDescription(ans)
				<-gathered
				send(map[string]any{"type": "answer", "id": m.ID, "sdp": pc.LocalDescription().SDP})
			case "ice":
				if pc, ok := pcs[m.ID]; ok && m.Candidate != nil {
					pc.AddICECandidate(*m.Candidate)
				}
			case "close":
				if pc, ok := pcs[m.ID]; ok {
					pc.Close()
					delete(pcs, m.ID)
				}
			}
		}
	}()
	return ob
}

func waitFor(t *testing.T, timeout time.Duration, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if cond() {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for %s", what)
}

// Send the same H.264 fixture as an attendee, with an explicit browser label.
// Keep earlier cameras running while the next joins to exercise simultaneous slots.
func startCamera(t *testing.T, url, token, source, label string, frames [][]byte) func() {
	t.Helper()
	check := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	ws, _, err := websocket.DefaultDialer.Dial(url, nil)
	check(err)
	t.Cleanup(func() { ws.Close() })
	check(ws.SetReadDeadline(time.Now().Add(10 * time.Second)))
	check(ws.WriteJSON(map[string]any{"type": "handshake", "version": []string{"2"}, "id": source}))
	check(ws.WriteJSON(map[string]any{"type": "join", "kind": "join", "group": smokeGroup, "token": token}))
	pc, err := webrtc.NewAPI(webrtc.WithSettingEngine(settingEngine(url))).NewPeerConnection(webrtc.Configuration{})
	check(err)
	t.Cleanup(func() { pc.Close() })
	track, err := webrtc.NewTrackLocalStaticSample(videoCapability, "camera", source)
	check(err)
	_, err = pc.AddTransceiverFromTrack(track, webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionSendonly})
	check(err)
	offer, err := pc.CreateOffer(nil)
	check(err)
	gathered := webrtc.GatheringCompletePromise(pc)
	check(pc.SetLocalDescription(offer))
	select {
	case <-gathered:
	case <-time.After(5 * time.Second):
		t.Fatal("camera gathering timed out")
	}
	for {
		var msg galeneMessage
		check(ws.ReadJSON(&msg))
		switch msg.Type {
		case "joined":
			if msg.Kind != "join" {
				t.Fatalf("camera join: %v", msg.Kind)
			}
			check(ws.WriteJSON(map[string]any{"type": "offer", "source": source, "id": source + "-video",
				"label": label, "sdp": pc.LocalDescription().SDP}))
		case "answer":
			check(pc.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: msg.SDP}))
			stop := make(chan struct{})
			go func() {
				const interval = time.Second / 30
				tick := time.NewTicker(interval)
				defer tick.Stop()
				for i := 0; ; i++ {
					select {
					case <-stop:
						return
					case <-tick.C:
						if track.WriteSample(media.Sample{Data: frames[i%len(frames)], Duration: interval}) != nil {
							return
						}
					}
				}
			}()
			closeCamera := sync.OnceFunc(func() { close(stop); ws.Close(); pc.Close() })
			t.Cleanup(closeCamera)
			return closeCamera
		case "abort", "error":
			t.Fatalf("camera refused: %s", msg.Error)
		}
	}
}

func TestSmoke(t *testing.T) {
	if os.Getenv("SOLIN_BRIDGE_SMOKE") != "1" {
		t.Skip("set SOLIN_BRIDGE_SMOKE=1 to run the end-to-end smoke test")
	}
	galeneBin := smokeHelper(t, "SOLIN_GALENE", "galene")
	bin := smokeHelper(t, "SOLIN_GALENE_BRIDGE", "solin-galene-bridge")
	if _, err := exec.LookPath("ffmpeg"); err != nil {
		t.Fatal("ffmpeg not found")
	}
	tmp := t.TempDir()

	// Synthetic H.264: baseline, 1 s GOP, with access unit delimiters.
	h264 := filepath.Join(tmp, "test.h264")
	ff := exec.Command("ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=4",
		"-c:v", "libx264", "-profile:v", "baseline", "-level", "3.1", "-pix_fmt", "yuv420p", "-g", "30",
		"-x264-params", "aud=1:repeat-headers=1", "-tune", "zerolatency", "-b:v", "800k", "-f", "h264", h264)
	if out, err := ff.CombinedOutput(); err != nil {
		t.Fatalf("ffmpeg: %v\n%s", err, out)
	}
	raw, err := os.ReadFile(h264)
	if err != nil {
		t.Fatal(err)
	}
	aus := splitAccessUnits(raw)
	if len(aus) < 100 {
		t.Fatalf("only %d access units", len(aus))
	}

	// Galene with one token-only group.
	key := make([]byte, 32)
	rand.Read(key)
	root := filepath.Join(tmp, "galene")
	for _, d := range []string{"data", "groups", "static"} {
		os.MkdirAll(filepath.Join(root, d), 0o755)
	}
	os.WriteFile(filepath.Join(root, "data", "config.json"), []byte("{}"), 0o644)
	group, _ := json.Marshal(map[string]any{
		"codecs":   []string{"h264", "opus"},
		"authKeys": []map[string]string{{"kty": "oct", "alg": "HS256", "k": b64url(key)}},
	})
	os.WriteFile(filepath.Join(root, "groups", smokeGroup+".json"), group, 0o644)
	g := &galeneProc{t: t, bin: galeneBin, root: root, port: freePort(t), log: &lockedBuffer{}}
	t.Cleanup(func() {
		g.stop()
		if t.Failed() {
			t.Logf("--- galene ---\n%s", g.log.String())
		}
	})
	g.start()
	base := fmt.Sprintf("http://127.0.0.1:%d", g.port)
	aud := base + "/group/" + smokeGroup + "/"
	whip := base + "/group/" + smokeGroup + "/.whip"
	wsURL := fmt.Sprintf("ws://127.0.0.1:%d/ws", g.port)
	tok := func(user string, perms ...string) string { return signToken(key, user, aud, perms, time.Hour) }

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	// 1. The hall program: video + PCM through publish.
	ref, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	refAddr := ref.LocalAddr().String()
	refPort := fmt.Sprint(ref.LocalAddr().(*net.UDPAddr).Port)
	ref.Close()
	program := startBridge(t, bin, "publish(program)", "publish", "--whip", whip, "--token", tok("hall-program", "present"), "--echo-ref-port", refPort)
	go feed(ctx, program.stdin, aus)
	program.waitEvent(t, 20*time.Second, "event", "state", "state", "connected")
	t.Log("program publisher connected")

	// 2. A browser-like observer receives both tracks; the audio is the sine.
	ob := runObserver(ctx, t, wsURL, tok("observer"))
	waitFor(t, 20*time.Second, "observer media", func() bool {
		return ob.videoPackets.Load() > 100 && ob.audioPackets.Load() > 100
	})
	rms := math.Float64frombits(ob.audioRMS.Load())
	if rms < 0.1 || rms > 0.4 { // a 0.3 sine has RMS 0.21
		t.Fatalf("observer audio RMS %.3f, want about 0.21", rms)
	}
	t.Logf("observer: %d video, %d audio packets, audio RMS %.3f", ob.videoPackets.Load(), ob.audioPackets.Load(), rms)
	stats := program.waitEvent(t, 12*time.Second, "event", "stats")
	if stats["video_kbps"].(float64) <= 0 || stats["audio_kbps"].(float64) <= 0 {
		t.Fatalf("stats = %v", stats)
	}
	t.Logf("program stats: %v", stats)

	// 3. The hall receiver ignores the program and plays a commenter.
	var ports []string
	var readers []*net.UDPConn
	for range 4 {
		reader, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
		if err != nil {
			t.Fatal(err)
		}
		defer reader.Close()
		readers = append(readers, reader)
		ports = append(ports, fmt.Sprint(reader.LocalAddr().(*net.UDPAddr).Port))
	}
	rx := startBridge(t, bin, "receive", "receive", "--ws", wsURL, "--group", smokeGroup, "--token", tok("hall-rx"),
		"--ignore-user", "hall-program", "--gain", "0", "--echo-ref-addr", refAddr, "--video-ports", strings.Join(ports, ","))
	rx.waitEvent(t, 10*time.Second, "event", "state", "state", "connected")
	commenter := startBridge(t, bin, "publish(commenter)", "publish", "--whip", whip, "--token", tok("Ana Souza", "present"))
	commenterCtx, stopCommenter := context.WithCancel(ctx)
	go feed(commenterCtx, commenter.stdin, nil)
	commenter.waitEvent(t, 20*time.Second, "event", "state", "state", "connected")
	ev := rx.waitEvent(t, 15*time.Second, "event", "stream", "state", "started")
	if ev["user"] != "Ana Souza" {
		t.Fatalf("receive started a stream from %v, want only the commenter", ev["user"])
	}
	if ev["source"] == "" || ev["source"] == nil {
		t.Fatal("missing Galene source")
	}
	stats = program.waitEvent(t, 12*time.Second, "event", "stats")
	if echo, ok := stats["echo"].(map[string]any); !ok || echo["reference"] != true {
		t.Fatalf("no echo reference: %v", stats)
	}
	stopCommenter() // closes the commenter's stdin
	if code := commenter.waitExit(t, 10*time.Second); code != 0 {
		t.Fatalf("commenter exit code %d", code)
	}
	ev = rx.waitEvent(t, 10*time.Second, "event", "stream", "state", "stopped")
	if ev["user"] != "Ana Souza" {
		t.Fatalf("stopped event for %v", ev["user"])
	}
	if strings.Contains(rx.stderr.String(), "hall-program\" started") {
		t.Fatal("receive played the hall's own program")
	}
	t.Log("receive played and released the commenter, ignored the program")

	var stops []func()
	for _, n := range []int{4, 2, 3, 1} {
		source := fmt.Sprint("device", n)
		stop := startCamera(t, wsURL, tok(source, "present"), source, fmt.Sprint("participant-", n), aus)
		event := rx.waitEvent(t, 12*time.Second, "event", "video", "state", "started", "source", source, "slot", fmt.Sprint(n))
		reader := readers[n-1]
		reader.SetReadDeadline(time.Now().Add(2 * time.Second))
		data := make([]byte, 2048)
		size, err := reader.Read(data)
		var packet rtp.Packet
		if err != nil || packet.Unmarshal(data[:size]) != nil || packet.PayloadType != 96 || len(packet.Payload) == 0 {
			t.Fatalf("slot %d: invalid video: %v", n, err)
		}
		stops = append(stops, func() {
			stop()
			rx.waitEvent(t, 10*time.Second, "event", "video", "state", "stopped", "source", source, "id", event["id"].(string), "slot", fmt.Sprint(n))
		})
	}
	for _, stop := range stops {
		stop()
	}
	t.Log("four cameras forwarded and released by source, stream ID and slot")

	// 4. Galene restarts: both bridges reconnect on their own.
	g.stop()
	program.waitEvent(t, 15*time.Second, "event", "state", "state", "reconnecting")
	rx.waitEvent(t, 15*time.Second, "event", "state", "state", "reconnecting")
	g.start()
	program.waitEvent(t, 30*time.Second, "event", "state", "state", "connected")
	rx.waitEvent(t, 30*time.Second, "event", "state", "state", "connected")
	t.Log("both bridges reconnected after a Galene restart")

	// 5. Refused tokens exit with code 3.
	bad := signToken([]byte("wrong key"), "intruder", aud, []string{"present"}, time.Hour)
	badPub := startBridge(t, bin, "publish(bad)", "publish", "--whip", whip, "--token", bad)
	if code := badPub.waitExit(t, 15*time.Second); code != exitAuth {
		t.Fatalf("publish with a bad token exited %d, want %d", code, exitAuth)
	}
	badRx := startBridge(t, bin, "receive(bad)", "receive", "--ws", wsURL, "--group", smokeGroup, "--token", bad, "--gain", "0")
	if code := badRx.waitExit(t, 15*time.Second); code != exitAuth {
		t.Fatalf("receive with a bad token exited %d, want %d", code, exitAuth)
	}

	// 6. EOF works on every platform. Windows does not support os.Interrupt.
	cancel()
	if code := program.waitExit(t, 10*time.Second); code != 0 {
		t.Fatalf("publisher exit after EOF: %d", code)
	}
	if !strings.Contains(program.stderr.String(), "WHIP DELETE: 200") {
		t.Fatalf("program did not delete its WHIP resource on shutdown")
	}
	if runtime.GOOS != "windows" {
		if err := rx.cmd.Process.Signal(os.Interrupt); err != nil {
			t.Fatal(err)
		}
		if code := rx.waitExit(t, 10*time.Second); code != 0 {
			t.Fatalf("receiver exit after SIGINT: %d", code)
		}
	}
}
