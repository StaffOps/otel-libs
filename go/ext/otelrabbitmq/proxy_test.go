package otelrabbitmq

import (
	"io"
	"net"
	"sync"
	"testing"
)

// tcpProxy sits between a client and the broker, so a test can pause the
// broker's replies (hold), drop every connection (kill) and refuse new ones,
// to make the closes and recoveries of design MQ-D13 and MQ-D24 happen on a
// real broker at a chosen moment.
type tcpProxy struct {
	ln     net.Listener
	target string

	mu     sync.Mutex
	conns  []net.Conn
	refuse bool
	gate   chan struct{} // nil: open; else closed by release
	quit   chan struct{}
	wg     sync.WaitGroup
}

func newTCPProxy(t *testing.T, target string) *tcpProxy {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	p := &tcpProxy{ln: ln, target: target, quit: make(chan struct{})}
	p.wg.Add(1)
	go p.accept()
	t.Cleanup(p.close)
	return p
}

func (p *tcpProxy) addr() string { return p.ln.Addr().String() }

func (p *tcpProxy) accept() {
	defer p.wg.Done()
	for {
		c, err := p.ln.Accept()
		if err != nil {
			return
		}
		p.mu.Lock()
		refuse := p.refuse
		p.mu.Unlock()
		if refuse {
			_ = c.Close()
			continue
		}
		s, err := net.Dial("tcp", p.target)
		if err != nil {
			_ = c.Close()
			continue
		}
		p.mu.Lock()
		select {
		case <-p.quit:
			// close() ran during the dial: never Add to the WaitGroup it waits on.
			p.mu.Unlock()
			_ = c.Close()
			_ = s.Close()
			return
		default:
		}
		p.conns = append(p.conns, c, s)
		p.wg.Add(2)
		p.mu.Unlock()
		go func() { defer p.wg.Done(); _, _ = io.Copy(s, c); _ = s.Close(); _ = c.Close() }()
		go func() { defer p.wg.Done(); p.copyHeld(c, s); _ = s.Close(); _ = c.Close() }()
	}
}

// copyHeld copies the broker's bytes to the client, waiting at the gate.
func (p *tcpProxy) copyHeld(dst, src net.Conn) {
	buf := make([]byte, 32*1024)
	for {
		n, err := src.Read(buf)
		if n > 0 {
			p.mu.Lock()
			gate := p.gate
			p.mu.Unlock()
			if gate != nil {
				select {
				case <-gate:
				case <-p.quit:
					return
				}
			}
			if _, werr := dst.Write(buf[:n]); werr != nil {
				return
			}
		}
		if err != nil {
			return
		}
	}
}

// hold pauses the broker's replies until release.
func (p *tcpProxy) hold() {
	p.mu.Lock()
	if p.gate == nil {
		p.gate = make(chan struct{})
	}
	p.mu.Unlock()
}

func (p *tcpProxy) release() {
	p.mu.Lock()
	if p.gate != nil {
		close(p.gate)
		p.gate = nil
	}
	p.mu.Unlock()
}

// kill drops every current connection (the client reads EOF).
func (p *tcpProxy) kill() {
	p.mu.Lock()
	conns := p.conns
	p.conns = nil
	p.mu.Unlock()
	for _, c := range conns {
		_ = c.Close()
	}
}

func (p *tcpProxy) setRefuse(v bool) {
	p.mu.Lock()
	p.refuse = v
	p.mu.Unlock()
}

func (p *tcpProxy) close() {
	select {
	case <-p.quit:
		return
	default:
	}
	p.mu.Lock()
	close(p.quit)
	p.mu.Unlock()
	_ = p.ln.Close()
	p.release()
	p.kill()
	p.wg.Wait()
}
