package driver

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"os"
	"sync/atomic"
	"time"

	"github.com/ibm/ibm-block-csi-driver/node/logger"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

type Config struct {
	MaxGiveUpTimeout time.Duration
	SocketPath       string // e.g., "/csi/quiesce.sock"
}

type Tracker struct {
	cfg          Config
	inFlight     atomic.Int32
	shuttingDown atomic.Bool
}

func NewTracker(cfg Config) *Tracker {
	return &Tracker{cfg: cfg}
}

func (t *Tracker) TryBeginOp(opName string) (func(), error) {
	if t == nil {
		return func() {}, nil
	}

	if t.shuttingDown.Load() {
		return nil, status.Errorf(codes.Unavailable, "CSI driver is shutting down; rejecting new %s", opName)
	}

	t.inFlight.Add(1)

	// Double-check after incrementing to close the race window
	if t.shuttingDown.Load() {
		t.inFlight.Add(-1)
		return nil, status.Errorf(codes.Unavailable, "CSI driver is shutting down; rejecting new %s", opName)
	}

	return func() {
		t.inFlight.Add(-1)
	}, nil
}

func (t *Tracker) MarkShuttingDown() {
	if t.shuttingDown.CompareAndSwap(false, true) {
		logger.Infof("Shutdown gate closed: new NodeUnstageVolume calls will now be rejected")
	}
}

func (t *Tracker) WaitUntilQuiescent(ctx context.Context) error {
	// Reject all new NodeUnstageVolume calls immediately
	t.MarkShuttingDown()

	deadline := time.Now().Add(t.cfg.MaxGiveUpTimeout)
	ticker := time.NewTicker(500 * time.Millisecond)
	defer ticker.Stop()

	for {
		inFlight := t.inFlight.Load()
		if inFlight == 0 {
			logger.Infof("No in-flight NodeUnstageVolume calls remaining. Proceeding with shutdown.")
			return nil
		}

		if time.Now().After(deadline) {
			logger.Warningf("PreStop give-up timeout (%v) reached with %d in-flight unstages. Forcing shutdown.",
				t.cfg.MaxGiveUpTimeout, inFlight)
			return nil
		}

		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-ticker.C:
		}
	}
}

func (t *Tracker) StartUnixServer(ctx context.Context) error {
	_ = os.Remove(t.cfg.SocketPath)

	listener, err := net.Listen("unix", t.cfg.SocketPath)
	if err != nil {
		return fmt.Errorf("failed to listen on %s: %w", t.cfg.SocketPath, err)
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/prestop", func(w http.ResponseWriter, r *http.Request) {
		// Use a background context bounded by MaxGiveUpTimeout so client disconnects
		// don't abort the quiescence check prematurely.
		waitCtx, cancel := context.WithTimeout(context.Background(), t.cfg.MaxGiveUpTimeout+5*time.Second)
		defer cancel()

		_ = t.WaitUntilQuiescent(waitCtx)
		w.WriteHeader(http.StatusOK)
	})

	srv := &http.Server{Handler: mux}

	go func() {
		<-ctx.Done()
		// Also close the gate if SIGTERM arrives directly (e.g., manual kill or preStop skipped)
		t.MarkShuttingDown()

		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = srv.Shutdown(shutdownCtx)
		_ = os.Remove(t.cfg.SocketPath)
	}()

	logger.Infof("Starting preStop Unix socket server on %s", t.cfg.SocketPath)
	if err := srv.Serve(listener); err != nil && err != http.ErrServerClosed {
		return fmt.Errorf("prestop unix server failed: %w", err)
	}
	return nil
}

func RunPreStopClient(socketPath string, timeout time.Duration) error {
	client := &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return (&net.Dialer{}).DialContext(ctx, "unix", socketPath)
			},
		},
	}

	resp, err := client.Get("http://unix/prestop")
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	return nil
}
