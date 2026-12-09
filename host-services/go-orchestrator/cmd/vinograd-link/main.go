// Package main implements `vinograd-link`, the bench client for the
// simulated sensor/board link.
//
// It is a real protocol peer: it verifies the HMAC on every frame, checks
// sequence monotonicity and reports counts. It does not trust the sender.
package main

import (
	"bufio"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"net"
	"os"
	"strings"
	"time"
)

type frame struct {
	Device      string   `json:"device"`
	Seq         int64    `json:"seq"`
	TsUs        int64    `json:"ts_us"`
	RangeM      float64  `json:"range_m"`
	VelMps      *float64 `json:"vel_mps,omitempty"`
	Flux        *int     `json:"flux,omitempty"`
	TempC       *float64 `json:"temp_c,omitempty"`
	PressureHpa *float64 `json:"pressure_hpa,omitempty"`
	BtnArm      *int     `json:"btn_arm,omitempty"`
	BtnAbort    *int     `json:"btn_abort,omitempty"`
	MAC         string   `json:"mac"`
}

func macFor(key []byte, f frame) string {
	payload := fmt.Sprintf("%s|%d|%d|%.3f", f.Device, f.Seq, f.TsUs, f.RangeM)
	h := hmac.New(sha256.New, key)
	h.Write([]byte(payload))
	return hex.EncodeToString(h.Sum(nil))
}

func main() {
	addr := flag.String("addr", "127.0.0.1:47010", "simulator address")
	keyfile := flag.String("keyfile", "", "file containing a hex HMAC key")
	expect := flag.Int64("expect", 0, "expected frame count (0 = until close)")
	timeout := flag.Duration("timeout", 10*time.Second, "dial/read timeout")
	flag.Parse()

	if *keyfile == "" {
		fmt.Fprintln(os.Stderr, `{"error":"keyfile_required"}`)
		os.Exit(2)
	}
	raw, err := os.ReadFile(*keyfile)
	if err != nil {
		fmt.Fprintf(os.Stderr, `{"error":"keyfile","reason":%q}`+"\n", err.Error())
		os.Exit(2)
	}
	key, err := hex.DecodeString(strings.TrimSpace(string(raw)))
	if err != nil || len(key) < 16 {
		fmt.Fprintln(os.Stderr, `{"error":"key_invalid"}`)
		os.Exit(2)
	}

	// Retry briefly: the README starts the simulator in the background
	// on the previous line, so a single dial can lose the race with its
	// listen() and make the documented first-run command fail.
	deadline := time.Now().Add(*timeout)
	var conn net.Conn
	for {
		conn, err = net.DialTimeout("tcp", *addr, time.Second)
		if err == nil {
			break
		}
		if time.Now().After(deadline) {
			fmt.Fprintf(os.Stderr, `{"error":"dial","reason":%q}`+"\n", err.Error())
			os.Exit(3)
		}
		time.Sleep(100 * time.Millisecond)
	}
	defer conn.Close()
	_ = conn.SetReadDeadline(time.Now().Add(*timeout))

	var n, bad, lastSeq int64 = 0, 0, -1
	devicesCount := make(map[string]int64)
	firstErr := ""
	sc := bufio.NewScanner(conn)
	sc.Buffer(make([]byte, 64*1024), 1<<20)
	for sc.Scan() {
		var f frame
		if err := json.Unmarshal(sc.Bytes(), &f); err != nil {
			bad++
			if firstErr == "" {
				firstErr = "bad_json"
			}
			continue
		}
		n++
		devicesCount[f.Device]++
		want := macFor(key, f)
		if !hmac.Equal([]byte(want), []byte(f.MAC)) {
			bad++
			if firstErr == "" {
				firstErr = fmt.Sprintf("mac_mismatch seq=%d", f.Seq)
			}
		}
		if lastSeq >= 0 && f.Seq != lastSeq+1 {
			bad++
			if firstErr == "" {
				firstErr = fmt.Sprintf("seq_gap %d->%d", lastSeq, f.Seq)
			}
		}
		lastSeq = f.Seq
		if *expect > 0 && n >= *expect {
			break
		}
	}
	out := map[string]any{"frames": n, "errors": bad, "devices": devicesCount}
	if firstErr != "" {
		out["first_error"] = firstErr
	}
	b, _ := json.Marshal(out)
	fmt.Println(string(b))
	if bad > 0 {
		os.Exit(4)
	}
	if *expect > 0 && n != *expect {
		os.Exit(5)
	}
}
