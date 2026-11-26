package dev.fleetrelay.core;

import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateResult;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.core.model.StateResult;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.RetryCandidate;
import java.time.Duration;
import java.time.Instant;
import java.util.List;

/**
 * {@code control.Store} ({@code internal/control/store.go}). Go's {@code context.Context} is dropped; a Go
 * {@code error} is thrown ({@link ControlException} for sentinel errors, any other runtime exception for
 * infrastructure errors). Go's {@code (Command, bool, error)} returns are {@link CreateResult}, {@link StateResult},
 * {@link PrepareResult} and {@link DeadlineResolution}.
 */
public interface Store {

    void ping();

    /**
     * Devices in the store. The memory store returns an empty list when there are none; the PostgreSQL store returns
     * {@code null} (Go's nil slice). Both shapes are what {@code GET /v1/devices} returns.
     */
    List<Device> listDevices();

    DeviceSession registerSession(Device device, String gatewayId, Instant now);

    Lease acquireLease(String deviceId, String operatorId, Duration ttl, Instant now);

    Lease renewLease(String leaseId, String operatorId, Duration ttl, Instant now);

    Lease releaseLease(String leaseId, String operatorId, Instant now);

    CreateResult createCommand(CreateCommandRequest request, Instant now);

    Command getCommand(String id);

    StateResult transitionCommand(String id, CommandStatus to, String detail, Instant now);

    StateResult markDispatched(DispatchReceipt receipt, Instant now);

    StateResult acknowledge(Ack ack, Instant now);

    CommandAttempt createAttempt(String commandId, String gatewayId, long generation, Instant routedAt,
            Instant deadline);

    PrepareResult prepareOutboxCommand(String id, Instant now);

    List<RetryCandidate> listRetryCandidates(Instant now, int limit);

    DeadlineResolution resolveAttemptDeadline(String id, int maxAttempts, Instant now);

    List<OutboxItem> claimOutbox(int limit);

    void markOutboxPublished(String id, Instant now);
}
