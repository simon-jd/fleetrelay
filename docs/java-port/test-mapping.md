# Go to Java test mapping (phase 1)

Status is the result of `java/scripts/mvn -B verify` (summary: `docs/evidence/2026-11-26-refactor-verify/`).
That command runs Surefire unit tests and Failsafe Docker integration tests. The integration tests use
Testcontainers `postgres:17.6-alpine` with the real `migrations/*.up.sql` applied to an isolated schema per
test (the Java port of `internal/testutil/postgres.go`). `java/scripts/mvn` selects a JDK 25 when `JAVA_HOME`
is older; `java/mvnw` alone follows `JAVA_HOME`. The old `build/phase1-verify.log` path is git-ignored and is
not the record of this run.

| Go file | Go test | Java class | Java method | Status |
|---|---|---|---|---|
| internal/control/service_test.go | TestLeaseFencingAndIdempotentCommand | dev.fleetrelay.core.ControlServiceTest | testLeaseFencingAndIdempotentCommand | pass |
| internal/control/service_test.go | TestStaleSessionAndLateAckReconciliation | dev.fleetrelay.core.ControlServiceTest | testStaleSessionAndLateAckReconciliation | pass |
| internal/control/service_test.go | TestConcurrentLeaseHasSingleWinner | dev.fleetrelay.core.ControlServiceTest | testConcurrentLeaseHasSingleWinner | pass |
| internal/control/service_test.go | TestStateMachineProperty | dev.fleetrelay.core.ControlServiceTest | testStateMachineProperty | pass |
| internal/control/service_test.go | TestFastAckIsAtomicAndBoundToAttempt | dev.fleetrelay.core.ControlServiceTest | testFastAckIsAtomicAndBoundToAttempt | pass |
| internal/control/service_test.go | TestListDevicesReflectsPresence | dev.fleetrelay.core.ControlServiceTest | testListDevicesReflectsPresence | pass |
| internal/control/postgres/delivery_integration_test.go | TestAttemptAndDeliveryCommitTogether | dev.fleetrelay.store.DeliveryIntegrationIT | testAttemptAndDeliveryCommitTogether | pass |
| internal/control/postgres/delivery_integration_test.go | TestUnpublishedAttemptSurvivesReopenWithoutBudgetConsumption | dev.fleetrelay.store.DeliveryIntegrationIT | testUnpublishedAttemptSurvivesReopenWithoutBudgetConsumption | pass |
| internal/control/postgres/delivery_integration_test.go | TestConcurrentAttemptCreatorsHaveOneDurableIntent | dev.fleetrelay.store.DeliveryIntegrationIT | testConcurrentAttemptCreatorsHaveOneDurableIntent | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/session_replacement | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[session_replacement] | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/lease_release | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[lease_release] | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/command_expiry | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[command_expiry] | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/terminal_ack | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[terminal_ack] | pass |
| internal/control/postgres/outbox_integration_test.go | TestOutboxRetrySurvivesReopenAndRejectsStaleFailure | dev.fleetrelay.store.OutboxIntegrationIT | testOutboxRetrySurvivesReopenAndRejectsStaleFailure | pass |
| internal/control/postgres/outbox_integration_test.go | TestOutboxRetryMigrationPreservesExistingRows | dev.fleetrelay.store.OutboxIntegrationIT | testOutboxRetryMigrationPreservesExistingRows | pass |
| internal/control/postgres/outbox_integration_test.go | TestOutboxDeferralCancellationAndBounds | dev.fleetrelay.store.OutboxIntegrationIT | testOutboxDeferralCancellationAndBounds | pass (cancelled context modelled as an interrupted thread) |

Summary: 13 Go test functions -> 13 Java test methods; counting the 4 subtests of TestDeliveryFencesAndExpiry
individually (one parameterised invocation each), 16 Go test cases -> 16 Java test cases.

Java tests with no single Go test function (JSON goldens, config differential, store contract, leadership and
the other `*IT` classes) are outside the table above. They are not a port of those 13 functions.

## Not yet ported

16 Go test functions have no Java counterpart yet: journal 5, dispatcher 7, controlhttp 2, relay 1,
`tests/integration` 1. Do not treat a nearby Java test as covering one of these.

| Go file | Go test |
|---|---|
| cmd/device-sim/journal_test.go | TestJournalReplayAfterReopenAndFingerprintConflict |
| cmd/device-sim/journal_test.go | TestJournalRejectsCorruptionWrongDeviceAndConcurrentOwner |
| cmd/device-sim/journal_test.go | TestJournalPersistenceFailureRequiresRestart |
| cmd/device-sim/journal_test.go | TestJournalConcurrentDuplicateHasOneSimulatedEffect |
| cmd/device-sim/journal_test.go | TestJournalCancellationAndFences |
| cmd/dispatcher/outbox_test.go | TestPublicationBackoffBounds |
| cmd/dispatcher/delivery_integration_test.go | TestRedisPublicationFailureReusesDurableDelivery |
| cmd/dispatcher/delivery_integration_test.go | TestConfirmationFailureDefersSameDelivery |
| cmd/dispatcher/outbox_metrics_integration_test.go | TestOutboxMetricsIncludeDelayedRowsAndFailClosed |
| cmd/dispatcher/outbox_metrics_integration_test.go | TestOutboxItemTimeoutDoesNotCancelNextRow |
| cmd/dispatcher/outbox_progress_integration_test.go | TestOutboxBatchPublishesNewCommittedIntentWithoutAnotherTick |
| cmd/dispatcher/outbox_progress_integration_test.go | TestOutboxBatchMakesProgressPastPoisonRows |
| internal/controlhttp/server_test.go | TestInternalEndpointRequiresSharedToken |
| internal/controlhttp/server_test.go | TestReadinessFailsClosed |
| internal/relay/outbound_test.go | TestBoundedReliableAndCoalescedTelemetry |
| tests/integration/runtime_test.go | TestRealServicesDeliverCommandToSimulator |
