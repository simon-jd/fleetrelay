# Go to Java test mapping

Status is the result of `java/scripts/mvn -B clean verify` (phase-2 summary: `docs/evidence/2026-11-28-phase2-verify/`; phase-3 summary: `docs/evidence/2026-12-03-phase3-verify/`).
That command runs Surefire unit tests and Failsafe Docker integration tests. The integration tests use
Testcontainers `postgres:17.6-alpine` with the real `migrations/*.up.sql` applied to an isolated schema per
test (the Java port of `internal/testutil/postgres.go`). The Redis fixture takes its image tag from
`tests/integration/compose.yml`, or uses `FLEETRELAY_TEST_REDIS_ADDR` when it is set. `java/scripts/mvn` selects
a JDK 25 when `JAVA_HOME` is older; `java/mvnw` alone follows `JAVA_HOME`.

Phase 1 ported the 13 Go test functions of `internal/control` and `internal/control/postgres`. Phase 2 ported
the other 16. The Package column names the package that ported each one. The per-package records (commands,
counts, deviations, Java-only tests) stay in `docs/java-port/phase2/P2-*.md`.

`TestMappingTest` uses the Go parser to find test declarations, including unnamed parameters, and compares each
function’s discovered `t.Run` names with its documented scenarios in both directions. Each row must name an existing JUnit test method
and report a passing result. The four delivery scenarios must match the Java method's `@ValueSource`. The check
also resolves each class in the Java-only list to its module and requires an empty list of unported Go tests.

`TestMappingReportsIT` reads reports from the current Maven session. For the four delivery scenarios it matches
the declared parameter values and the number of passing XML cases. The service delivery IT records separate
results for its Java and Go invocations. Each service set requires exactly one row and its own passing evidence.

| Go file | Go test | Java class | Java method | Package | Status |
|---|---|---|---|---|---|
| internal/control/service_test.go | TestLeaseFencingAndIdempotentCommand | dev.fleetrelay.core.ControlServiceTest | testLeaseFencingAndIdempotentCommand | phase 1 | pass |
| internal/control/service_test.go | TestStaleSessionAndLateAckReconciliation | dev.fleetrelay.core.ControlServiceTest | testStaleSessionAndLateAckReconciliation | phase 1 | pass |
| internal/control/service_test.go | TestConcurrentLeaseHasSingleWinner | dev.fleetrelay.core.ControlServiceTest | testConcurrentLeaseHasSingleWinner | phase 1 | pass |
| internal/control/service_test.go | TestStateMachineProperty | dev.fleetrelay.core.ControlServiceTest | testStateMachineProperty | phase 1 | pass |
| internal/control/service_test.go | TestFastAckIsAtomicAndBoundToAttempt | dev.fleetrelay.core.ControlServiceTest | testFastAckIsAtomicAndBoundToAttempt | phase 1 | pass |
| internal/control/service_test.go | TestListDevicesReflectsPresence | dev.fleetrelay.core.ControlServiceTest | testListDevicesReflectsPresence | phase 1 | pass |
| internal/control/postgres/delivery_integration_test.go | TestAttemptAndDeliveryCommitTogether | dev.fleetrelay.store.DeliveryIntegrationIT | testAttemptAndDeliveryCommitTogether | phase 1 | pass |
| internal/control/postgres/delivery_integration_test.go | TestUnpublishedAttemptSurvivesReopenWithoutBudgetConsumption | dev.fleetrelay.store.DeliveryIntegrationIT | testUnpublishedAttemptSurvivesReopenWithoutBudgetConsumption | phase 1 | pass |
| internal/control/postgres/delivery_integration_test.go | TestConcurrentAttemptCreatorsHaveOneDurableIntent | dev.fleetrelay.store.DeliveryIntegrationIT | testConcurrentAttemptCreatorsHaveOneDurableIntent | phase 1 | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/session_replacement | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[session_replacement] | phase 1 | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/lease_release | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[lease_release] | phase 1 | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/command_expiry | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[command_expiry] | phase 1 | pass |
| internal/control/postgres/delivery_integration_test.go | TestDeliveryFencesAndExpiry/terminal_ack | dev.fleetrelay.store.DeliveryIntegrationIT | testDeliveryFencesAndExpiry[terminal_ack] | phase 1 | pass |
| internal/control/postgres/outbox_integration_test.go | TestOutboxRetrySurvivesReopenAndRejectsStaleFailure | dev.fleetrelay.store.OutboxIntegrationIT | testOutboxRetrySurvivesReopenAndRejectsStaleFailure | phase 1 | pass |
| internal/control/postgres/outbox_integration_test.go | TestOutboxRetryMigrationPreservesExistingRows | dev.fleetrelay.store.OutboxIntegrationIT | testOutboxRetryMigrationPreservesExistingRows | phase 1 | pass |
| internal/control/postgres/outbox_integration_test.go | TestOutboxDeferralCancellationAndBounds | dev.fleetrelay.store.OutboxIntegrationIT | testOutboxDeferralCancellationAndBounds | phase 1 | pass (cancelled context modelled as an interrupted thread) |
| internal/controlhttp/server_test.go | TestInternalEndpointRequiresSharedToken | dev.fleetrelay.controlapi.ServerTest | testInternalEndpointRequiresSharedToken | P2-3 | pass |
| internal/controlhttp/server_test.go | TestReadinessFailsClosed | dev.fleetrelay.controlapi.ServerTest | testReadinessFailsClosed | P2-3 | pass |
| internal/relay/outbound_test.go | TestBoundedReliableAndCoalescedTelemetry | dev.fleetrelay.relay.OutboundTest | boundedReliableAndCoalescedTelemetry | P2-5 | pass |
| cmd/dispatcher/outbox_test.go | TestPublicationBackoffBounds | dev.fleetrelay.dispatcher.OutboxTest | publicationBackoffBounds | P2-4 | pass |
| cmd/dispatcher/delivery_integration_test.go | TestRedisPublicationFailureReusesDurableDelivery | dev.fleetrelay.dispatcher.DeliveryIntegrationIT | publicationFailureReusesDurableDelivery | P2-4 | pass (one JUnit case; Go subtests [before_xadd, after_xadd_lost_reply] run in turn with `after = false` and `after = true`) |
| cmd/dispatcher/delivery_integration_test.go | TestConfirmationFailureDefersSameDelivery | dev.fleetrelay.dispatcher.DeliveryIntegrationIT | confirmationFailureDefersSameDelivery | P2-4 | pass |
| cmd/dispatcher/outbox_metrics_integration_test.go | TestOutboxMetricsIncludeDelayedRowsAndFailClosed | dev.fleetrelay.dispatcher.OutboxMetricsIntegrationIT | metricsIncludeDelayedRowsAndFailClosed | P2-4 | pass |
| cmd/dispatcher/outbox_metrics_integration_test.go | TestOutboxItemTimeoutDoesNotCancelNextRow | dev.fleetrelay.dispatcher.OutboxMetricsIntegrationIT | itemTimeoutDoesNotCancelNextRow | P2-4 | pass |
| cmd/dispatcher/outbox_progress_integration_test.go | TestOutboxBatchPublishesNewCommittedIntentWithoutAnotherTick | dev.fleetrelay.dispatcher.OutboxProgressIntegrationIT | oneBatchPublishesTheNewDelivery | P2-4 | pass |
| cmd/dispatcher/outbox_progress_integration_test.go | TestOutboxBatchMakesProgressPastPoisonRows | dev.fleetrelay.dispatcher.OutboxProgressIntegrationIT | progressPastPoisonRows | P2-4 | pass |
| cmd/device-sim/journal_perf_test.go | TestJournalWorkload | dev.fleetrelay.devicesim.JournalParityTest | durableWorkloadMatchesGoSnapshots | Journal | pass |
| cmd/device-sim/journal_serialization_test.go | TestJournalSnapshotCompatibilityAndBound | dev.fleetrelay.devicesim.JournalParityTest | snapshotSurvivesEscapedIdsAndReopen | Journal | pass |
| cmd/device-sim/journal_serialization_test.go | TestJournalRejectsTrailingDataBeyondReadLimit | dev.fleetrelay.devicesim.JournalSizeTest | oneLookaheadByteRejectsEvenWhitespaceBeyondAValidPrefix | Journal | pass |
| cmd/device-sim/journal_trace_test.go | TestJournalTrace | dev.fleetrelay.devicesim.JournalParityTest | rejectedDeliveriesCannotChangeTheJournal | Journal | pass |
| cmd/device-sim/journal_test.go | TestJournalReplayAfterReopenAndFingerprintConflict | dev.fleetrelay.devicesim.JournalTest | replayAfterReopenAndFingerprintConflict | P2-8 | pass |
| cmd/device-sim/journal_test.go | TestJournalRejectsCorruptionWrongDeviceAndConcurrentOwner | dev.fleetrelay.devicesim.JournalTest | rejectsCorruptionWrongDeviceAndConcurrentOwner | P2-8 | pass |
| cmd/device-sim/journal_test.go | TestJournalPersistenceFailureRequiresRestart | dev.fleetrelay.devicesim.JournalTest | persistenceFailureRequiresRestart | P2-8 | pass |
| cmd/device-sim/journal_test.go | TestJournalConcurrentDuplicateHasOneSimulatedEffect | dev.fleetrelay.devicesim.JournalTest | concurrentDuplicateHasOneSimulatedEffect | P2-8 | pass |
| cmd/device-sim/journal_test.go | TestJournalCancellationAndFences | dev.fleetrelay.devicesim.JournalTest | cancellationAndFences | P2-8 | pass |
| tests/integration/runtime_test.go | TestRealServicesDeliverCommandToSimulator | dev.fleetrelay.it.RealServicesDeliverCommandToSimulatorIT | realServicesDeliverCommandToSimulator[java] | P2-10 | pass (the four Java boot jars; the JVM has no race detector, so the `WARNING: DATA RACE` log check cannot fire here, inventory §16 it-no-jvm-race-detector) |
| tests/integration/runtime_test.go | TestRealServicesDeliverCommandToSimulator | dev.fleetrelay.it.RealServicesDeliverCommandToSimulatorIT | realServicesDeliverCommandToSimulator[go] | P2-10 | pass (the same Java test against the four Go services built with `go build -race`, as `scripts/test-integration.sh` builds them; the race check is live) |

Summary: 29 Go test functions -> 29 Java test methods (phase 1 13, P2-3 2, P2-4 7, P2-5 1, P2-8 5, P2-10 1),
in 33 rows. Counting Go subtests individually, 33 Go test cases -> 33 Java test cases. The counts match but are
not one to one: the 4 subtests of TestDeliveryFencesAndExpiry are one parameterised invocation each; the 2
subtests of TestRedisPublicationFailureReusesDurableDelivery run in one JUnit case; TestRealServicesDeliverCommandToSimulator,
one Go case, is two parameterised invocations, `[java]` and `[go]`.

Before P2-10, P2-6 and P2-7 ran the Go test TestRealServicesDeliverCommandToSimulator unchanged with the Java
stream-gateway swapped in (`java/scripts/runtime-matrix --java stream-gateway`; P2-6.md:37, P2-7.md:21). That runs
the Go test; it is not a Java port, so neither package has a row.

## Java-only tests

Java test classes that port no single Go test function are outside the table: goldens against Go generators,
Go-vs-Java differentials, process ITs, and jcstress tests. Phase 1 added the JSON goldens, config differential,
store contract, leadership and other `*IT` classes. Phase 2 added these, per module; each package doc says what
they check:

- `fleetrelay-test-support` (P2-1): RedisFixtureIT, FreezingTcpProxyTest, ManagedProcessTest, FreePortTest,
  GoBinariesTest.
- `fleetrelay-runtime` (P2-2): CtxTest, CtxCallTest, CtxCancelNonBlockingTest, WorkerGroupTest, GoSignalHookTest,
  GoTickerTest, GoHttpGoldenTest, GoMuxFilterTest.
- `control-api` (P2-3): ControlHttpContractTest (abstract) with ControlHttpMemoryTest and ControlHttpPostgresIT,
  ControlApiProcessIT, ConnectionRuleTest, ContainerDefaultsTest, WriteBoundaryTest, MuxFramingTest, HeadersTest,
  ReadyTimeoutTest, ControlHttpDisconnectTest, RoutesTest, RedisPresenceTest, RedisPresenceIT, StoreBoundTest,
  PgConnectExecutorTest.
- `dispatcher` (P2-4): LeaderExclusivityIT, LeaderFrozenPeerIT, RedisReconnectIT, RedisDialIT, RetryScanIT,
  CommandBytesDifferentialIT, DispatcherProcessIT, WorkerFailureTest, MetricsTextTest.
- `fleetrelay-relay` (P2-5): RegistryTest, RelayGoldenTest, and the second method of a mapped class,
  OutboundTest.copiesValuesAndKeepsOrder.
- `stream-gateway` (P2-6): ConnectStateMachineIT, DeliveryAckOrderingIT, ConsumerGroupReclaimIT, GatewayLivenessIT,
  GatewayProcessExitIT, PresenceGenerationIT, GatewayHttpTest, GoStructTextTest. (P2-7): EnvelopeReplayTest,
  WithDeviceGoldenTest, WsEncoderGoldenTest, WsOriginTest, GoUnicodeTablesTest, WatchLoopTest, ConsoleUnitTest,
  ConsoleProtocolIT, WsBackpressureIT, WsLifecycleIT, WsConcurrencyIT, TomcatCloseProbeIT.
- `device-sim` (Journal): JournalSizeTest.oversizedSnapshotCannotReplaceTheCommittedFile.
- `device-sim` (P2-8): FingerprintGoldenTest, JournalGoInteropTest, JournalPersistFaultTest, OwnerLockInteropTest,
  JournalExecuteOrderTest, SimulatorProtocolIT, JournalLoadDifferentialTest, JournalSyscallOrderIT, FixtureHashTest,
  JournalFingerprintPinTest, JournalOpenEdgeTest, ProcessEnvTest, SlogTest, PosixIoTest.
- `wsprobe` (P2-9): WsProbeTest, the port of the probe program `tests/e2e/wsprobe/main.go`, which has no Go test.
- `fleetrelay-core` (P2-11): GoEncodingGateTest, GoInputTest.
- `fleetrelay-it` (P2-10): GoWireTest (Go `json.Decoder` verdicts and `json.Marshal(time.Time)` from
  `go-fixtures/itgen.go.txt`), HarnessLifecycleTest (service ports, HTTP cancellation and build cleanup), TestMappingTest, TestMappingReportsIT.
- `jcstress-tests` (`src/main/java`, run by `java/scripts/jcstress-check`): PassSanityStress, ForbiddenSanityStress
  (P2-1); CtxCancelRaceStress, WorkerGroupShutdownRaceStress (P2-2); OutboundReliableStress,
  RegistryGenerationStress, TelemetryCoalesceStress (P2-5).

Phase 2 also added RedisObserverClassificationTest, which the list above left out:

- `dispatcher` (P2-15, package `dev.fleetrelay.dispatcher`): RedisObserverClassificationTest.

Phase 3 added these, per module, each with its Java package and the phase-3 package that added it; each package
doc in `docs/java-port/phase3/` says what they check:

- `fleetrelay-test-support` (P3-1, package `dev.fleetrelay.testsupport`): RedisUnixSocketFixtureIT.
- `fleetrelay-store` (package `dev.fleetrelay.store`): PgUrlDifferentialTest, PoolSettingsIT (P3-2);
  LeadershipPoolIsolationIT, OpenCancelIT, PgTransportFactoryTest, PgUrlSystemSourcesTest, StoreDeadlineTest,
  StoreHalfOpenIT, StoreLoginBoundTest, StoreLoginOptionsTest, StoreShutdownTest, StoreSocketFactoryIT (P3-3);
  PoolCreatorWakeIT, PoolCreatorWakeTest (P3-20); and a method of an existing class,
  PgUrlAndSqlTest.escapesThatAreNotUtf8FailClosedOutsideTheFragment (P3-21).
- `control-api` (package `dev.fleetrelay.controlapi`): HungStoreReplyIT (P3-3); PgRestartUnderLoadIT (P3-20).
- `dispatcher` (package `dev.fleetrelay.dispatcher`): DispatcherLoginTimeoutIT, DispatcherPostgresHalfOpenIT,
  DispatcherStartupSignalIT, HalfOpenRigIT, LeadershipHalfOpenIT (P3-3); DispatcherRedisUnixSocketIT,
  LettuceRedisUriTest (P3-5); DispatcherHttpDefaultsDiffIT (P3-10).
- `fleetrelay-core` (P3-4, package `dev.fleetrelay.core.json`): CommandPathNumberLimitTest, GoNamesTest,
  RestDecodeDifferentialTest.
- `fleetrelay-runtime` (package `dev.fleetrelay.runtime`): GoServerRulesTest (P3-10); GoDnsTest (P3-20).
- `stream-gateway`: DeliveryNumberLimitTest (P3-4, package `dev.fleetrelay.gateway.delivery`);
  DeliveryBatchIsolationTest, DeliveryStructPayloadDiffTest (P3-5, package `dev.fleetrelay.gateway.delivery`);
  GatewayRedisUriTest (P3-5, package `dev.fleetrelay.gateway.redis`); DeliveryNullEntryIT, GatewayReadyzCancelIT,
  GatewayReadyzRedisCancelIT, GatewayRedisUnixSocketIT (P3-5, package `dev.fleetrelay.gateway`);
  GatewayHttpDefaultsDiffIT (P3-10, package `dev.fleetrelay.gateway`); LargeStatusReplyRetireIT (P3-13, package
  `dev.fleetrelay.gateway`); ControlClientReplyTest (P3-13, package `dev.fleetrelay.gateway.connect`).
- `device-sim` (P3-19, package `dev.fleetrelay.devicesim`): ReadyFileTest.

Python unittest classes under `java/scripts/tests/` are not Java tests and are not listed here.

## Not yet ported

None. No Go test function remains unported: 29 of 29 have a Java counterpart in the table above.
