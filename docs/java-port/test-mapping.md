# Go to Java test mapping (phase 1)

Status is the result of `java/mvnw -f java/pom.xml verify` (log: `build/phase1-verify.log`). Integration tests run
against Testcontainers `postgres:17.6-alpine` with the real `migrations/*.up.sql` applied to an isolated schema per
test (the Java port of `internal/testutil/postgres.go`).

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

Java-only tests with no Go counterpart: `GoJsonTest` (5, core), `ContractTest` (5, contract), `PgUrlAndSqlTest` (4,
store), `DispatcherLeadershipIT` (1, store).
