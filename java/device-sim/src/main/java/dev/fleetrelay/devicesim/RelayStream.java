package dev.fleetrelay.devicesim;

import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.Channel;
import io.grpc.stub.ClientCallStreamObserver;
import io.grpc.stub.ClientResponseObserver;
import java.util.concurrent.LinkedBlockingQueue;

/**
 * One {@code Connect} call with Go's blocking {@code Send}/{@code Recv} shape.
 *
 * <p>{@link #recv} blocks for the next server message. Once the server ends the call, {@link #recv} returns the end
 * (Go's {@code io.EOF} for an OK status, otherwise the status error) and keeps returning it. A {@link #send} after the
 * call has ended fails as Go's {@code SendMsg} does, instead of being dropped silently by grpc-java. Sends are
 * serialized; {@link #cancel} cancels the call, which also wakes a blocked {@link #recv}.
 */
final class RelayStream implements ClientResponseObserver<Relay.ConnectRequest, Relay.ConnectResponse> {

    /** Go's {@code io.EOF}: the server finished the call with an OK status. */
    static final class EndOfStream extends RuntimeException {
        EndOfStream() {
            super("EOF", null, false, false);
        }
    }

    private record End(RuntimeException error) {}

    private final LinkedBlockingQueue<Object> inbound = new LinkedBlockingQueue<>();
    private final Object sendLock = new Object();
    private volatile ClientCallStreamObserver<Relay.ConnectRequest> requests;
    private volatile RuntimeException ended;

    private RelayStream() {}

    /** Starts {@code Connect} on {@code channel}. */
    static RelayStream open(Channel channel) {
        RelayStream stream = new RelayStream();
        DeviceRelayServiceGrpc.newStub(channel).connect(stream);
        return stream;
    }

    @Override
    public void beforeStart(ClientCallStreamObserver<Relay.ConnectRequest> requestStream) {
        this.requests = requestStream;
    }

    @Override
    public void onNext(Relay.ConnectResponse value) {
        inbound.add(value);
    }

    @Override
    public void onError(Throwable t) {
        RuntimeException error = t instanceof RuntimeException r ? r : new IllegalStateException(t);
        ended = error;
        inbound.add(new End(error));
    }

    @Override
    public void onCompleted() {
        RuntimeException error = new EndOfStream();
        ended = error;
        inbound.add(new End(error));
    }

    /** {@code stream.Recv()}. */
    Relay.ConnectResponse recv() throws InterruptedException {
        Object next = inbound.take();
        if (next instanceof End end) {
            inbound.add(end);
            throw end.error();
        }
        return (Relay.ConnectResponse) next;
    }

    /** {@code stream.Send(m)} under the send mutex. */
    void send(Relay.ConnectRequest message) {
        synchronized (sendLock) {
            RuntimeException end = ended;
            if (end != null) {
                throw end;
            }
            requests.onNext(message);
        }
    }

    /** Cancels the call (Go: the call context is cancelled). Taken under the send mutex; grpc-java's call is not
     * thread-safe. */
    void cancel() {
        synchronized (sendLock) {
            ClientCallStreamObserver<Relay.ConnectRequest> r = requests;
            if (r != null && ended == null) {
                r.cancel("context canceled", null);
            }
        }
    }
}
