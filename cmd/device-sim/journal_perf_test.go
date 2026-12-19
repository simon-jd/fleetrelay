package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"runtime"
	"runtime/pprof"
	"slices"
	"sync"
	"testing"
	"time"

	fleetrelayv1 "github.com/fleetrelay/fleetrelay/gen/fleetrelay/v1"
	"google.golang.org/protobuf/types/known/timestamppb"
)

const (
	devices      = 8
	existing     = 2048
	warm         = 8
	measured     = 192
	cool         = 4
	adapterDelay = 25 * time.Millisecond
)

func journalCommand(seq int) *fleetrelayv1.Command {
	c := testCommand()
	c.CommandId = fmt.Sprintf("inspection-%06d", seq)
	c.IdempotencyKey = "id-" + c.CommandId
	c.LeaseEpoch = uint64((seq-1)/256 + 1)
	c.DeviceSequence = uint64(seq)
	c.ExpiresAt = timestamppb.New(time.Date(2090, 1, 1, 0, 0, 0, 0, time.UTC))
	return c
}
func priorState(id string) journalSnapshot {
	m := make(map[string]cachedResult, existing)
	var epoch uint64
	for i := 1; i <= existing; i++ {
		c := journalCommand(i)
		fingerprint, err := commandFingerprint(c)
		if err != nil {
			panic(err)
		}
		epoch = c.LeaseEpoch
		m[c.CommandId] = cachedResult{Result: fleetrelayv1.AckResult_ACK_RESULT_SUCCEEDED, Detail: "executed by deterministic simulator", Fingerprint: fingerprint, Sequence: uint64(i), LeaseEpoch: epoch}
	}
	return journalSnapshot{Version: 1, DeviceID: id, LastSeq: existing, LeaseEpoch: epoch, Effects: existing, Executed: m}
}
func distribution(ns []int64) []float64 {
	slices.Sort(ns)
	var v []float64
	for _, p := range []float64{.50, .95, .99, .999} {
		v = append(v, float64(ns[int(math.Ceil(p*float64(len(ns))))-1])/1e6)
	}
	return v
}

// TestJournalWorkload runs only through the paired benchmark script. Every
// timed command uses the normal 25 ms simulator delay and a durable journal.
func TestJournalWorkload(t *testing.T) {
	sha := os.Getenv("FLEET_BENCH_REV")
	if sha == "" {
		t.Skip("opt-in durable benchmark")
	}
	var states [devices]*deviceState
	var ids [devices]string
	var paths [devices]string
	profile := os.Getenv("FLEET_BENCH_PROFILE")
	for i := range states {
		ids[i] = fmt.Sprintf("sensor-%d", i)
		paths[i] = filepath.Join(t.TempDir(), "state.json")
		raw, err := json.Marshal(priorState(ids[i]))
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(paths[i], raw, 0600); err != nil {
			t.Fatal(err)
		}
		states[i], err = openDeviceState(paths[i], ids[i])
		if err != nil {
			t.Fatal(err)
		}
	}
	commands := make([]*fleetrelayv1.Command, warm+measured+cool)
	for i := range commands {
		commands[i] = journalCommand(existing + 1 + i)
	}
	drive := func(first, n int) (fresh, replays []int64) {
		fresh, replays = make([]int64, n*devices), make([]int64, n*devices/4)
		begin := make(chan struct{})
		var group sync.WaitGroup
		for i, state := range states {
			group.Add(1)
			go func() {
				defer group.Done()
				<-begin
				deliver := func(command *fleetrelayv1.Command, want bool) int64 {
					started := time.Now()
					ack, actual, err := state.execute(t.Context(), ids[i], 1, command, adapterDelay)
					if err != nil || actual != want || ack == nil || ack.CommandId != command.CommandId || ack.DeviceId != ids[i] || ack.DeviceSequence != command.DeviceSequence || ack.LeaseEpoch != command.LeaseEpoch || ack.Result != fleetrelayv1.AckResult_ACK_RESULT_SUCCEEDED || ack.Detail != "executed by deterministic simulator" || ack.SessionGeneration != 1 {
						panic(fmt.Sprintf("unexpected ack %v fresh=%t err=%v", ack, actual, err))
					}
					return time.Since(started).Nanoseconds()
				}
				for k := 0; k < n; k++ {
					fresh[i*n+k] = deliver(commands[first+k], true)
					if k%4 == 3 {
						replays[(i*n+k)/4] = deliver(commands[first+k-3], false)
					}
				}
			}()
		}
		close(begin)
		group.Wait()
		return
	}
	drive(0, warm)
	runtime.GC()
	var f *os.File
	if profile != "" {
		var err error
		f, err = os.Create(profile)
		if err != nil {
			t.Fatal(err)
		}
		if err := pprof.StartCPUProfile(f); err != nil {
			t.Fatal(err)
		}
	}
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	started := time.Now()
	times, replays := drive(warm, measured)
	elapsed := time.Since(started).Seconds()
	runtime.ReadMemStats(&after)
	if f != nil {
		pprof.StopCPUProfile()
		if err := f.Close(); err != nil {
			t.Fatal(err)
		}
		runtime.GC()
		heap, err := os.Create(profile + ".alloc")
		if err != nil {
			t.Fatal(err)
		}
		if err := pprof.Lookup("allocs").WriteTo(heap, 0); err != nil {
			t.Fatal(err)
		}
		if err := heap.Close(); err != nil {
			t.Fatal(err)
		}
	}
	drive(warm+measured, cool)
	digest := sha256.New()
	for i, state := range states {
		if err := state.Close(); err != nil {
			t.Fatal(err)
		}
		reopened, err := openDeviceState(paths[i], ids[i])
		if err != nil {
			t.Fatal(err)
		}
		if reopened.snapshot.Effects != existing+uint64(len(commands)) {
			t.Fatal("incorrect effect count")
		}
		for _, c := range commands {
			if _, fresh, err := reopened.execute(t.Context(), ids[i], 1, c, adapterDelay); err != nil || fresh {
				t.Fatalf("replay after restart %v %t", err, fresh)
			}
		}
		if err := json.NewEncoder(digest).Encode(reopened.snapshot); err != nil {
			t.Fatal(err)
		}
		if err := reopened.Close(); err != nil {
			t.Fatal(err)
		}
	}
	evidence := map[string]any{
		"sha": sha, "go": runtime.Version(), "os": runtime.GOOS, "arch": runtime.GOARCH, "procs": runtime.GOMAXPROCS(0),
		"device_count": devices, "initial_entries": existing, "simulator_ms": adapterDelay.Milliseconds(), "fresh": len(times), "replays": len(replays),
		"seconds": elapsed, "fresh_per_s": float64(len(times)) / elapsed, "fresh_ms": distribution(times), "replay_ms": distribution(replays),
		"alloc_bytes_per_fresh": float64(after.TotalAlloc-before.TotalAlloc) / float64(len(times)),
		"allocs_per_fresh":      float64(after.Mallocs-before.Mallocs) / float64(len(times)),
		"gc_cycles":             after.NumGC - before.NumGC, "gc_pause_ms": float64(after.PauseTotalNs-before.PauseTotalNs) / 1e6,
		"snapshot_sha256": fmt.Sprintf("%x", digest.Sum(nil)), "profile": profile != "",
	}
	buf, err := json.Marshal(evidence)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Printf("JOURNAL %s\n", buf)
}
