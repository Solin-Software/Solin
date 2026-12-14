package main

// tunnel: the meeting's link to the hub (replaces frpc). Connects to wss://HUB/api/tunnel (port
// 443), authenticates with the meeting code and its secret, and serves every visitor request the
// hub sends (a yamux stream each, over the WebSocket) from the meeting web server on this machine.
// The hub's end is solin-hub/relay; the protocol is described there (main.go).
//
// Status on stdout, one JSON object per line:
//
//	{"event": "state", "state": "connecting" | "online" | "refused", "detail": "..."}
//
// "refused" carries the hub's reason (wrong secret, a daily limit); the tunnel retries as the hub says.

import (
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/gorilla/websocket"
	"github.com/hashicorp/yamux"
)

const tunnelMaxMessage = 4 << 20

type tunnelStartup struct {
	APIKey    string `json:"apiKey"`
	Secret    string `json:"secret"`
	UserAgent string `json:"userAgent"`
}

func readTunnelStartup(input io.Reader) (tunnelStartup, error) {
	const maxBytes = 1024
	data, err := io.ReadAll(io.LimitReader(input, maxBytes+1))
	defer clear(data)
	var startup tunnelStartup
	if err != nil || len(data) > maxBytes || json.Unmarshal(data, &startup) != nil ||
		strings.TrimSpace(startup.APIKey) == "" || strings.TrimSpace(startup.Secret) == "" ||
		strings.ContainsAny(startup.APIKey, "\r\n") || strings.ContainsAny(startup.UserAgent, "\r\n") {
		return tunnelStartup{}, errors.New("tunnel: invalid startup data")
	}
	return startup, nil
}

type tunnelHello struct {
	Code    string `json:"code"`
	Secret  string `json:"secret"`
	Version string `json:"version"`
}

type tunnelAnswer struct {
	OK         bool   `json:"ok,omitempty"`
	Error      string `json:"error,omitempty"`
	RetryAfter int    `json:"retryAfter,omitempty"`
}

type tunnelRefused struct {
	reason     string
	retryAfter time.Duration
}

func (e *tunnelRefused) Error() string { return e.reason }

type tunnelClient struct {
	url, code, secret, target, apiKey, userAgent string
	connect                                      string // dial this host:port instead of the URL's (tests, local hubs)
	tls                                          *tls.Config
	onState                                      func(state, detail string)
}

// connectOnce opens the tunnel and serves it until it drops.
func (c *tunnelClient) connectOnce() error {
	dialer := websocket.Dialer{HandshakeTimeout: 15 * time.Second, TLSClientConfig: c.tls,
		Proxy: http.ProxyFromEnvironment, ReadBufferSize: 32 << 10, WriteBufferSize: 32 << 10}
	if c.connect != "" {
		dialer.Proxy = nil
		dialer.NetDial = func(network, _ string) (net.Conn, error) { return net.Dial(network, c.connect) }
	}
	ws, resp, err := dialer.Dial(c.url, http.Header{"User-Agent": {c.userAgent}, "Authorization": {"Bearer " + c.apiKey}})
	if err != nil {
		if resp != nil {
			return fmt.Errorf("the hub answered %s", resp.Status)
		}
		return err
	}
	data, _ := json.Marshal(tunnelHello{Code: c.code, Secret: c.secret, Version: version})
	_ = ws.SetWriteDeadline(time.Now().Add(10 * time.Second))
	if err := ws.WriteMessage(websocket.TextMessage, data); err != nil {
		_ = ws.Close()
		return err
	}
	_ = ws.SetReadDeadline(time.Now().Add(15 * time.Second))
	var a tunnelAnswer
	kind, msg, err := ws.ReadMessage()
	if err != nil || kind != websocket.TextMessage || json.Unmarshal(msg, &a) != nil {
		_ = ws.Close()
		if err == nil {
			err = errors.New("the hub sent an unexpected answer")
		}
		return err
	}
	if !a.OK {
		_ = ws.Close()
		return &tunnelRefused{reason: a.Error, retryAfter: time.Duration(a.RetryAfter) * time.Second}
	}
	_ = ws.SetReadDeadline(time.Time{})
	_ = ws.SetWriteDeadline(time.Time{})
	ws.SetReadLimit(tunnelMaxMessage)
	cfg := yamux.DefaultConfig()
	cfg.EnableKeepAlive = true
	cfg.KeepAliveInterval = 15 * time.Second
	cfg.ConnectionWriteTimeout = 20 * time.Second
	cfg.LogOutput = io.Discard
	mux, err := yamux.Server(newWSStream(ws), cfg)
	if err != nil {
		_ = ws.Close()
		return err
	}
	defer mux.Close()
	c.onState("online", "")
	for {
		stream, err := mux.Accept()
		if err != nil {
			return fmt.Errorf("the connection to the hub dropped: %v", err)
		}
		go c.forward(stream)
	}
}

// forward connects one visitor connection to the meeting web server.
func (c *tunnelClient) forward(stream net.Conn) {
	defer stream.Close()
	local, err := net.DialTimeout("tcp", c.target, 5*time.Second)
	if err != nil {
		return
	}
	defer local.Close()
	done := make(chan struct{}, 2)
	go func() {
		_, _ = io.Copy(local, stream)
		if tc, ok := local.(*net.TCPConn); ok {
			_ = tc.CloseWrite()
		}
		done <- struct{}{}
	}()
	go func() { _, _ = io.Copy(stream, local); done <- struct{}{} }()
	<-done
	<-done
}

// run keeps the tunnel open: reconnects after a drop (1 s doubling to 30 s; fast again after a
// tunnel that stayed up a minute), and after a refusal waits as long as the hub asks (10 s at least).
func (c *tunnelClient) run(stop <-chan struct{}) {
	delays := newBackoff(time.Second, 30*time.Second)
	for {
		c.onState("connecting", "")
		started := time.Now()
		err := c.connectOnce()
		var wait time.Duration
		var refused *tunnelRefused
		if errors.As(err, &refused) {
			c.onState("refused", refused.reason)
			wait = max(refused.retryAfter, 10*time.Second)
		} else {
			c.onState("connecting", err.Error())
			if time.Since(started) > time.Minute {
				delays.Reset()
			}
			wait = delays.Next()
		}
		select {
		case <-stop:
			return
		case <-time.After(wait):
		}
	}
}

func runTunnel(args []string) error {
	fs := flag.NewFlagSet("tunnel", flag.ContinueOnError)
	url := fs.String("url", "", "the hub's tunnel endpoint, wss://HUB/api/tunnel")
	code := fs.String("code", "", "the meeting code")
	target := fs.String("target", "", "host:port of the meeting web server (on this machine)")
	caFile := fs.String("ca-file", "", "trust only this CA (a local development hub)")
	connect := fs.String("connect", "", "dial this host:port instead of the hub's address (development)")
	if err := fs.Parse(args); err != nil {
		return withCode(exitUsage, err)
	}
	if !strings.HasPrefix(*url, "wss://") || *code == "" || *target == "" {
		return withCode(exitUsage, errors.New("tunnel: --url wss://..., --code and --target are required"))
	}
	startup, err := readTunnelStartup(os.Stdin)
	_ = os.Stdin.Close()
	if err != nil {
		return withCode(exitUsage, err)
	}
	tlsConfig := &tls.Config{MinVersion: tls.VersionTLS12}
	if *caFile != "" {
		pem, err := os.ReadFile(*caFile)
		if err != nil {
			return withCode(exitUsage, err)
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return withCode(exitUsage, fmt.Errorf("tunnel: no certificate in %s", *caFile))
		}
		tlsConfig.RootCAs = pool
	}
	events := newEmitter()
	c := &tunnelClient{apiKey: startup.APIKey, userAgent: startup.UserAgent,
		url: *url, code: *code, secret: startup.Secret, target: *target, connect: *connect, tls: tlsConfig,
		onState: func(state, detail string) {
			logf := "tunnel: %s"
			if detail != "" {
				logf += " (" + strings.ReplaceAll(detail, "%", "%%") + ")"
			}
			log.Printf(logf, state)
			events.emit(map[string]string{"event": "state", "state": state, "detail": detail})
		}}
	c.run(nil) // runs until Solin stops the process
	return nil
}
