// Go orchestrator: host-side supervision, health checks and aggregation.
//
// Why Go here: a single dependency-free binary is ideal for station
// tooling and process supervision. It runs on the ground host only -
// never on the target MCU.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const version = "2.0.0"

func emit(v interface{}) {
	b, err := json.Marshal(v)
	if err != nil {
		fmt.Fprintf(os.Stderr, "{\"error\":\"json_encode:%v\"}\n", err)
		os.Exit(3)
	}
	fmt.Println(string(b))
}

func cmdHealth(root string) int {
	tools := map[string]bool{}
	for _, name := range []string{"gcc", "g++", "python3", "cargo", "go", "javac", "node", "make"} {
		_, err := exec.LookPath(name)
		tools[name] = err == nil
	}
	artifacts := map[string]bool{}
	for _, rel := range []string{
		"build/bin/sim-engine", "build/bin/test_sensors", "build/bin/rust-guard",
		"build/bin/telemetry-monitor", "build/bin/go-orchestrator",
		"build/bin/ts-validate.js", "build/bin/ts-gate.js",
	} {
		_, err := os.Stat(filepath.Join(root, rel))
		artifacts[rel] = err == nil
	}
	emit(map[string]interface{}{
		"command": "health", "version": version, "root": root,
		"tools": tools, "artifacts": artifacts, "schema": FieldCount,
	})
	return 0
}

type aggregateSummary struct {
	Rows        int64
	CorruptRows int64
	FaultRows   int64
	Means       map[string]float64
}

// aggregateReader is the pure, fuzzable core of cmdAggregate. It never panics on
// malformed input: every parse failure becomes a corrupt row or an error.
func aggregateReader(r io.Reader) (aggregateSummary, error) {
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	summary := aggregateSummary{Means: map[string]float64{}}
	sums := map[string]float64{}
	first := true
	limits := map[string][2]float64{}
	for name, b := range FloatBounds {
		limits[name] = [2]float64{b.Min, b.Max}
	}
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if first {
			first = false
			if line != ExpectedHeader {
				return summary, fmt.Errorf("header_mismatch")
			}
			continue
		}
		if line == "" {
			continue
		}
		fields := strings.Split(line, ",")
		if len(fields) != FieldCount {
			summary.CorruptRows++
			continue
		}
		bad := false
		for name, idx := range ColIndex {
			if name == "seq" || name == "timestamp_us" {
				continue
			}
			v, err := strconv.ParseFloat(fields[idx], 64)
			if err != nil || math.IsNaN(v) || math.IsInf(v, 0) {
				bad = true
				break
			}
			if b, ok := limits[name]; ok && (v < b[0] || v > b[1]) {
				bad = true
				break
			}
			sums[name] += v
		}
		if bad {
			summary.CorruptRows++
			continue
		}
		summary.Rows++
		if v, err := strconv.ParseFloat(fields[ColIndex["faults"]], 64); err == nil && v != 0 {
			summary.FaultRows++
		}
	}
	if err := sc.Err(); err != nil {
		return summary, fmt.Errorf("read:%w", err)
	}
	for name, s := range sums {
		if summary.Rows > 0 {
			summary.Means[name] = s / float64(summary.Rows)
		}
	}
	return summary, nil
}

func cmdAggregate(path string) int {
	f, err := os.Open(path)
	if err != nil {
		fmt.Fprintf(os.Stderr, "{\"error\":\"cannot_open:%v\"}\n", err)
		return 2
	}
	defer f.Close()

	summary, err := aggregateReader(f)
	if err != nil {
		if err.Error() == "header_mismatch" {
			fmt.Fprintf(os.Stderr, "{\"error\":\"header_mismatch\"}\n")
		} else {
			fmt.Fprintf(os.Stderr, "{\"error\":\"%v\"}\n", err)
		}
		return 2
	}
	emit(map[string]interface{}{
		"command": "aggregate", "rows": summary.Rows, "corrupt_rows": summary.CorruptRows,
		"fault_rows": summary.FaultRows, "means": summary.Means, "schema": FieldCount,
	})
	return 0
}

// cmdSupervise runs the engine as a child process with a watchdog and
// bounded automatic restarts. This is the "communication/process
// failure detection + automatic recovery" behaviour, exercised for real
// against an actual child process rather than described in a comment.
func cmdSupervise(args []string) int {
	root := "."
	scenario := ""
	output := filepath.Join("build", "supervised.csv")
	maxRestarts := 2
	timeout := 20 * time.Second
	for i := 0; i < len(args); i += 2 {
		if i+1 >= len(args) {
			break
		}
		switch args[i] {
		case "--root":
			root = args[i+1]
		case "--scenario":
			scenario = args[i+1]
		case "--output":
			output = args[i+1]
		case "--max-restarts":
			maxRestarts, _ = strconv.Atoi(args[i+1])
		case "--timeout-seconds":
			if n, err := strconv.Atoi(args[i+1]); err == nil {
				timeout = time.Duration(n) * time.Second
			}
		}
	}
	if scenario == "" {
		fmt.Fprintln(os.Stderr, "{\"error\":\"usage:supervise --scenario PATH\"}")
		return 2
	}
	engine := filepath.Join(root, "build", "bin", "sim-engine")
	// exec.Command resolves a relative path against the *current* process
	// directory, not Cmd.Dir, so make it absolute before spawning.
	if abs, err := filepath.Abs(engine); err == nil {
		engine = abs
	}
	if _, err := os.Stat(engine); err != nil {
		fmt.Fprintf(os.Stderr, "{\"error\":\"engine_missing:%v\"}\n", err)
		return 2
	}

	attempts := 0
	var lastErr string
	for attempts <= maxRestarts {
		attempts++
		ctx, cancel := context.WithTimeout(context.Background(), timeout)
		cmd := exec.CommandContext(ctx, engine, "run", "--scenario", scenario, "--output", output)
		cmd.Dir = root
		start := time.Now()
		out, err := cmd.CombinedOutput()
		elapsed := time.Since(start)
		watchdogFired := ctx.Err() == context.DeadlineExceeded
		cancel()
		if err == nil && !watchdogFired {
			emit(map[string]interface{}{
				"command": "supervise", "attempts": attempts, "ok": true,
				"elapsed_seconds": elapsed.Seconds(), "output": output,
				"engine_report": strings.TrimSpace(string(out)),
			})
			return 0
		}
		lastErr = strings.TrimSpace(string(out))
		if watchdogFired {
			lastErr = "watchdog_timeout"
		}
		// Exponential backoff, bounded: a crash loop must not spin.
		time.Sleep(time.Duration(attempts) * 200 * time.Millisecond)
	}
	emit(map[string]interface{}{
		"command": "supervise", "attempts": attempts, "ok": false, "last_error": lastErr,
	})
	return 3
}

func cmdSelfcheck() int {
	failures := []string{}
	if FieldCount <= 0 {
		failures = append(failures, "field_count_not_positive")
	}
	if _, ok := ColIndex["timestamp_us"]; !ok {
		failures = append(failures, "missing_timestamp_column")
	}
	if _, ok := FloatBounds["lat_deg"]; !ok {
		failures = append(failures, "missing_lat_bounds")
	}
	if len(ColIndex) != FieldCount {
		failures = append(failures, "colindex_size_mismatch")
	}
	ok := len(failures) == 0
	emit(map[string]interface{}{"command": "selfcheck", "ok": ok, "failures": failures})
	if ok {
		return 0
	}
	return 3
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: go-orchestrator health|aggregate|supervise|selfcheck")
		os.Exit(2)
	}
	switch os.Args[1] {
	case "health":
		root := "."
		if len(os.Args) > 2 {
			root = os.Args[2]
		}
		os.Exit(cmdHealth(root))
	case "aggregate":
		if len(os.Args) < 3 {
			fmt.Fprintln(os.Stderr, "usage: go-orchestrator aggregate <csv>")
			os.Exit(2)
		}
		os.Exit(cmdAggregate(os.Args[2]))
	case "supervise":
		os.Exit(cmdSupervise(os.Args[2:]))
	case "selfcheck":
		os.Exit(cmdSelfcheck())
	default:
		fmt.Fprintln(os.Stderr, "unknown command")
		os.Exit(2)
	}
}
