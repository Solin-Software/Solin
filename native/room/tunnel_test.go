package main

import (
	"bufio"
	"encoding/json"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
	"github.com/hashicorp/yamux"
)

// fakeHub is the hub's end of a tunnel (solin-hub/relay, reduced): it checks the hello and,
// when accepted, hands the yamux session to the test.
type fakeHub struct {
	secret   string
	refusal  tunnelAnswer
	sessions chan *yamux.Session
	hellos   chan tunnelHello
}

func (h *fakeHub) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Header.Get("Authorization") != "Bearer test-app" || r.UserAgent() != "Solin/1 (linux)" {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	ws, err := (&websocket.Upgrader{}).Upgrade(w, r, nil)
	if err != nil {
		return
	}
	var hello tunnelHello
	if _, data, err := ws.ReadMessage(); err != nil || json.Unmarshal(data, &hello) != nil {
		_ = ws.Close()
		return
	}
	h.hellos <- hello
	answer := tunnelAnswer{OK: true}
	if hello.Secret != h.secret {
		answer = tunnelAnswer{Error: "unknown meeting code or wrong secret", RetryAfter: 60}
	} else if h.refusal.Error != "" {
		answer = h.refusal
	}
	data, _ := json.Marshal(answer)
	_ = ws.WriteMessage(websocket.TextMessage, data)
	if !answer.OK {
		_ = ws.Close()
		return
	}
	mux, err := yamux.Client(newWSStream(ws), nil)
	if err != nil {
		return
	}
	h.sessions <- mux
}

func newFakeHub(t *testing.T) (*fakeHub, *httptest.Server, *httptest.Server) {
	hub := &fakeHub{secret: "s3cret", sessions: make(chan *yamux.Session, 4), hellos: make(chan tunnelHello, 4)}
	server := httptest.NewServer(hub)
	t.Cleanup(server.Close)
	meeting := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = fmt.Fprintf(w, "meeting %s %s", r.Method, r.URL.Path)
	}))
	t.Cleanup(meeting.Close)
	return hub, server, meeting
}

func tunnelTo(server, meeting *httptest.Server, secret string, states chan string) *tunnelClient {
	return &tunnelClient{apiKey: "test-app", userAgent: "Solin/1 (linux)", url: "ws" + strings.TrimPrefix(server.URL, "http"), code: "k7m4p2", secret: secret,
		target: strings.TrimPrefix(meeting.URL, "http://"),
		onState: func(state, detail string) {
			if states != nil {
				states <- state + " " + detail
			}
		}}
}

// visit sends one HTTP request through the tunnel, as the hub does for a visitor.
func visit(t *testing.T, mux *yamux.Session, path string) string {
	stream, err := mux.Open()
	if err != nil {
		t.Fatal(err)
	}
	defer stream.Close()
	_, _ = fmt.Fprintf(stream, "GET %s HTTP/1.1\r\nHost: meet.example.test\r\nConnection: close\r\n\r\n", path)
	resp, err := http.ReadResponse(bufio.NewReader(stream), nil)
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(resp.Body)
	return string(body)
}

func TestTunnelStartup(t *testing.T) {
	input := `{"apiKey":"test-app","secret":"meeting-secret","userAgent":"Solin/1 (linux)"}`
	got, err := readTunnelStartup(strings.NewReader(input))
	if err != nil || got.APIKey != "test-app" || got.Secret != "meeting-secret" || got.UserAgent != "Solin/1 (linux)" {
		t.Fatal("valid startup data was not delivered")
	}
	for _, bad := range []string{"", input[:len(input)-1], input + input, input + strings.Repeat(" ", 1024),
		`{"apiKey":"test-app"}`, `{"secret":"meeting-secret"}`, `{"apiKey":"test-app\r\n","secret":"meeting-secret"}`} {
		got, err := readTunnelStartup(strings.NewReader(bad))
		if err == nil || got != (tunnelStartup{}) || strings.Contains(err.Error(), "test-app") || strings.Contains(err.Error(), "meeting-secret") {
			t.Fatal("invalid startup data must fail closed without disclosing credentials")
		}
	}
}

func TestTunnelServesVisitorsFromTheMeeting(t *testing.T) {
	hub, server, meeting := newFakeHub(t)
	states := make(chan string, 8)
	go func() { _ = tunnelTo(server, meeting, "s3cret", states).connectOnce() }()
	hello := <-hub.hellos
	if hello.Code != "k7m4p2" || hello.Secret != "s3cret" || hello.Version != version {
		t.Fatalf("hello %+v", hello)
	}
	mux := <-hub.sessions
	if s := <-states; s != "online " {
		t.Fatalf("state %q", s)
	}
	for i := range 20 {
		if got := visit(t, mux, fmt.Sprintf("/k7m4p2/p%d", i)); got != fmt.Sprintf("meeting GET /k7m4p2/p%d", i) {
			t.Fatalf("visit %d: %q", i, got)
		}
	}
}

func TestTunnelRefusalCarriesTheHubsReason(t *testing.T) {
	hub, server, meeting := newFakeHub(t)
	err := tunnelTo(server, meeting, "wrong", nil).connectOnce()
	var refused *tunnelRefused
	if !errors.As(err, &refused) || !strings.Contains(refused.reason, "wrong secret") || refused.retryAfter != time.Minute {
		t.Fatalf("%v", err)
	}
	hub.refusal = tunnelAnswer{Error: "this meeting link has been open 8 h in the last 24 h, its daily limit", RetryAfter: 3600}
	err = tunnelTo(server, meeting, "s3cret", nil).connectOnce()
	if !errors.As(err, &refused) || !strings.Contains(refused.reason, "daily limit") {
		t.Fatalf("%v", err)
	}
}

func TestTunnelReconnectsAfterADrop(t *testing.T) {
	hub, server, meeting := newFakeHub(t)
	states := make(chan string, 16)
	stop := make(chan struct{})
	defer close(stop)
	go tunnelTo(server, meeting, "s3cret", states).run(stop)
	first := <-hub.sessions
	_ = first.Close()
	select {
	case second := <-hub.sessions:
		if got := visit(t, second, "/k7m4p2/back"); got != "meeting GET /k7m4p2/back" {
			t.Fatalf("after reconnecting: %q", got)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("the tunnel did not reconnect")
	}
	var seen []string
	for len(states) > 0 {
		seen = append(seen, <-states)
	}
	if !strings.Contains(strings.Join(seen, "|"), "connecting the connection to the hub dropped") {
		t.Fatalf("states %v", seen)
	}
}

func TestTunnelCommand(t *testing.T) {
	if args := flag.Args(); len(args) != 0 && args[0] == "tunnel" {
		// Exercise the real flag parser, stdin handoff and output streams in a child.
		if err := runTunnel(args[1:]); err != nil {
			t.Fatal(err)
		}
		return
	}
	const code = "0123456789abcdef0123456789abcdef"
	hub := &fakeHub{secret: "test-secret", hellos: make(chan tunnelHello, 1)}
	hub.refusal = tunnelAnswer{Error: "private reply " + code + " test-app " + hub.secret}
	routes := http.NewServeMux()
	routes.Handle("/api/tunnel", hub)
	server := httptest.NewTLSServer(routes)
	defer server.Close()
	ca := filepath.Join(t.TempDir(), "ca.pem")
	cert := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw})
	if err := os.WriteFile(ca, cert, 0600); err != nil {
		t.Fatal(err)
	}
	bridge := startBridge(t, os.Args[0], "tunnel", "-test.run=^TestTunnelCommand$", "--", "tunnel",
		"--url", "wss"+strings.TrimPrefix(server.URL, "https")+"/api/tunnel", "--code", code,
		"--target", "127.0.0.1:8780", "--ca-file", ca)
	startup := tunnelStartup{APIKey: "test-app", Secret: hub.secret, UserAgent: "Solin/1 (linux)"}
	if err := json.NewEncoder(bridge.stdin).Encode(startup); err != nil {
		t.Fatal(err)
	}
	if err := bridge.stdin.Close(); err != nil {
		t.Fatal(err)
	}
	bridge.waitEvent(t, 10*time.Second, "state", "refused")
	// Wait for stderr to drain before checking the log.
	if err := bridge.cmd.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	bridge.waitExit(t, 5*time.Second)
	if hello := <-hub.hellos; hello.Code != code || hello.Secret != hub.secret {
		t.Fatal("tunnel hello did not preserve the route and secret")
	}
	for _, private := range []string{"private reply", code, "test-app", hub.secret} {
		if strings.Contains(bridge.stderr.String(), private) {
			t.Fatal("private tunnel data appeared in logs")
		}
	}
}
