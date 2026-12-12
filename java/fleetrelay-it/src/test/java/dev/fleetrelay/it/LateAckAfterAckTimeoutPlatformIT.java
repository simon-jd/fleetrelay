package dev.fleetrelay.it;

/** The inherited scenarios run against fresh packaged services with platform threads. */
class LateAckAfterAckTimeoutPlatformIT extends LateAckAfterAckTimeoutIT {
    @Override
    String mode() {
        return "platform";
    }
}
