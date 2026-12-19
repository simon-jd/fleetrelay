package main

import (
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

func TestJournalSnapshotCompatibilityAndBound(t *testing.T) {
	path := filepath.Join(t.TempDir(), "sim.json")
	device := "device\"-上游"
	s, err := openDeviceState(path, device)
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		if s != nil {
			s.Close()
		}
	}()
	for i := 1; i <= 70; i++ {
		c := testCommand()
		c.CommandId = fmt.Sprintf("cmd-%03d / <&> \n\t \"%c", 100-i, 'a'+i)
		c.DeviceSequence = uint64(i)
		c.LeaseEpoch = uint64(i/7 + 1)
		c.ExpiresAt = timestamppb.New(time.Unix(3000000000, 0))
		ack, fresh, err := s.execute(t.Context(), device, 1, c, 0)
		if err != nil || !fresh || ack.Result != fleetrelayv1.AckResult_ACK_RESULT_SUCCEEDED {
			t.Fatal(ack, fresh, err)
		}
		data, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		var decoded journalSnapshot
		if err := json.Unmarshal(data, &decoded); err != nil || !reflect.DeepEqual(s.snapshot, decoded) {
			t.Fatalf("v1 mismatch %v", err)
		}
		if i%11 == 0 {
			if err := s.Close(); err != nil {
				t.Fatal(err)
			}
			s, err = openDeviceState(path, device)
			if err != nil {
				t.Fatal(err)
			}
			if _, fresh, err := s.execute(t.Context(), device, 1, c, 0); err != nil || fresh {
				t.Fatal("duplicate effect after reopen")
			}
		}
	}
}

func TestJournalRejectsTrailingDataBeyondReadLimit(t *testing.T) {
	path := filepath.Join(t.TempDir(), "sim.json")
	state := newDeviceState()
	state.snapshot.DeviceID = "sensor"
	raw, err := json.Marshal(state.snapshot)
	if err != nil {
		t.Fatal(err)
	}
	data := make([]byte, 16<<20)
	for i := range data {
		data[i] = ' '
	}
	copy(data, raw)
	if err := os.WriteFile(path, append(data, 'x'), 0600); err != nil {
		t.Fatal(err)
	}
	if s, err := openDeviceState(path, "sensor"); err == nil {
		s.Close()
		t.Fatal("ignored trailing bytes outside the old limit")
	}
}
