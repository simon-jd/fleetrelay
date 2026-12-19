package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	fleetrelayv1 "github.com/fleetrelay/fleetrelay/gen/fleetrelay/v1"
	"google.golang.org/protobuf/types/known/timestamppb"
)

// Run this same trace against both revisions. Include rejected deliveries in
// the digest, and compare canonical snapshots instead of JSON map order.
func TestJournalTrace(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state.json")
	const id = "sim-restart"
	open := func() *deviceState {
		s, err := openDeviceState(path, id)
		if err != nil {
			t.Fatal(err)
		}
		return s
	}
	s := open()
	defer func() { s.Close() }()
	h := sha256.New()
	encode := json.NewEncoder(h)
	deliver := func(c *fleetrelayv1.Command, generation uint64, fresh bool, detail string) {
		t.Helper()
		ack, actual, err := s.execute(t.Context(), id, generation, c, 0)
		if err != nil || actual != fresh || ack == nil || ack.Detail != detail {
			t.Fatalf("delivery %q: ack=%v fresh=%t err=%v", c.CommandId, ack, actual, err)
		}
		if err = encode.Encode(ack); err != nil {
			t.Fatal(err)
		}
	}
	const success = "executed by deterministic simulator"
	for i := 1; i <= 96; i++ {
		c := journalCommand(i)
		c.CommandId = fmt.Sprintf("cmd-%03d\t☃\n<&>\\\"", 97-i)
		c.LeaseEpoch = uint64(2 + i/16)
		deliver(c, 1, true, success)
		if i%9 == 0 {
			if err := s.Close(); err != nil {
				t.Fatal(err)
			}
			s = open()
		}
		deliver(c, 2, false, "stale_session")
		c.SessionGeneration = 2
		deliver(c, 2, false, success)
		c.CommandType = "RETURN_HOME"
		deliver(c, 2, false, "command_fingerprint_conflict")
		c.CommandId = fmt.Sprintf("retry-%d", i)
		deliver(c, 2, false, "stale_sequence")
		c.LeaseEpoch = 1
		deliver(c, 2, false, "stale_lease")
		c.DeviceSequence++
		c.LeaseEpoch = s.snapshot.LeaseEpoch
		c.ExpiresAt = timestamppb.New(time.Unix(10, 0))
		deliver(c, 2, false, "expired")
		c.ExpiresAt = nil
		deliver(c, 2, false, "invalid_command")

		raw, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		var decoded journalSnapshot
		if err = json.Unmarshal(raw, &decoded); err != nil || !reflect.DeepEqual(s.snapshot, decoded) || decoded.Effects != uint64(i) {
			t.Fatalf("snapshot %d: %v", i, err)
		}
		if err = encode.Encode(decoded); err != nil {
			t.Fatal(err)
		}
	}
	fmt.Printf("TRACE %x\n", h.Sum(nil))
}
