package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;
import static org.junit.jupiter.api.Assertions.assertTimeoutPreemptively;

import io.lettuce.core.LettuceFutures;
import io.lettuce.core.RedisCommandExecutionException;
import io.lettuce.core.RedisCommandInterruptedException;
import io.lettuce.core.RedisCommandTimeoutException;
import io.lettuce.core.RedisConnectionException;
import io.lettuce.core.RedisException;
import io.lettuce.core.codec.StringCodec;
import io.lettuce.core.output.StatusOutput;
import io.lettuce.core.protocol.AsyncCommand;
import io.lettuce.core.protocol.Command;
import io.lettuce.core.protocol.CommandType;
import io.netty.channel.AbstractChannel;
import io.netty.channel.ChannelException;
import io.netty.channel.StacklessClosedChannelException;
import io.netty.channel.embedded.EmbeddedChannel;
import io.netty.handler.ssl.SslClosedEngineException;
import java.io.EOFException;
import java.io.IOException;
import java.net.SocketException;
import java.nio.channels.ClosedByInterruptException;
import java.nio.channels.ClosedChannelException;
import java.nio.channels.ClosedSelectorException;
import java.time.Duration;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/**
 * Which failures of the RedisReconnectIT observer's commands count as Redis being unavailable
 * ({@code RedisReconnectIT.Samples.unavailability}). Needs no Docker.
 */
class RedisObserverClassificationTest {

    static String unavailability(Throwable e) {
        return RedisReconnectIT.Samples.unavailability(e);
    }

    /** What netty fails a write with on a closed channel: its StacklessClosedChannelException. */
    static Throwable closedChannelWriteFailure() {
        EmbeddedChannel channel = new EmbeddedChannel();
        channel.close().syncUninterruptibly();
        Throwable cause = channel.writeAndFlush("CLIENT LIST").awaitUninterruptibly().cause();
        assertThat(cause).isNotNull();
        assertThat(cause.getClass().getName()).isEqualTo("io.netty.channel.StacklessClosedChannelException");
        assertThat(cause).isInstanceOf(ClosedChannelException.class);
        assertThat(cause.getClass()).isNotEqualTo(ClosedChannelException.class);
        return cause;
    }

    @Test
    void closedChannelCauseIsUnavailable() {
        assertThat(unavailability(new RedisException(new ClosedChannelException())))
                .isEqualTo("RedisException(ClosedChannelException)");
        // Any RedisException counts, and the event names its own class.
        assertThat(unavailability(new RedisCommandExecutionException("x", new ClosedChannelException())))
                .isEqualTo("RedisCommandExecutionException(ClosedChannelException)");
        // The outer message does not matter, not even a null one.
        assertThat(unavailability(new RedisException((String) null, new ClosedChannelException())))
                .isEqualTo("RedisException(ClosedChannelException)");
        // No state is kept between calls: the same exception gives the same text again.
        RedisException again = new RedisException(new ClosedChannelException());
        assertThat(unavailability(again)).isEqualTo("RedisException(ClosedChannelException)");
        assertThat(unavailability(again)).isEqualTo("RedisException(ClosedChannelException)");
    }

    @Test
    void closedChannelOneLevelDeeperIsUnavailable() {
        RedisException e = new RedisException("write failed", new IOException(new ClosedChannelException()));
        assertThat(unavailability(e)).isEqualTo("RedisException(ClosedChannelException)");
        // A checked wrapper that is not an IOException, as a future reports a failure, does not end the walk.
        assertThat(unavailability(new RedisException("x", new ExecutionException(new ClosedChannelException()))))
                .isEqualTo("RedisException(ClosedChannelException)");
    }

    @Test
    void closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable() {
        // A deep chain counts, and a wrapper class may appear more than once: seven levels, three of each wrapper.
        assertThat(unavailability(new RedisException("x", sixWrappersAround(new ClosedChannelException()))))
                .isEqualTo("RedisException(ClosedChannelException)");
        // That deep, the closed-channel exception need not be the root cause either: neither the first causes nor the
        // root cause alone decide.
        Throwable closed = new ClosedChannelException().initCause(new IOException("Broken pipe"));
        assertThat(unavailability(new RedisException("x", sixWrappersAround(closed))))
                .isEqualTo("RedisException(ClosedChannelException)");
        // Only a repeated exception object ends the walk, not a repeated message, also when both messages are null.
        Throwable sameMessage =
                new IOException("write failed", new IOException("write failed", new ClosedChannelException()));
        assertThat(unavailability(new RedisException("x", sameMessage)))
                .isEqualTo("RedisException(ClosedChannelException)");
        Throwable noMessages = new IllegalStateException().initCause(new ClosedChannelException());
        assertThat(unavailability(new RedisException("x", noMessages)))
                .isEqualTo("RedisException(ClosedChannelException)");
    }

    /** Three IOException wrappers around the cause, then three CompletionException wrappers around those. */
    static Throwable sixWrappersAround(Throwable cause) {
        Throwable chain = cause;
        for (int i = 0; i < 3; i++) {
            chain = new IOException(chain);
        }
        for (int i = 0; i < 3; i++) {
            chain = new CompletionException(chain);
        }
        return chain;
    }

    @Test
    void nettySubclassAsLettuceReportsItIsUnavailable() {
        // The failing run: a synchronous CLIENT LIST whose write failed on the closed channel. Lettuce's sync API
        // waits through Futures.awaitOrCancel (LettuceFutures.awaitOrCancel delegates to it), which wraps that cause in
        // a plain RedisException.
        Throwable closed = closedChannelWriteFailure();
        AsyncCommand<String, String, String> command =
                new AsyncCommand<>(new Command<>(CommandType.CLIENT, new StatusOutput<>(StringCodec.UTF8)));
        command.completeExceptionally(closed);
        Throwable e = catchThrowable(() -> LettuceFutures.awaitOrCancel(command, 1, TimeUnit.SECONDS));
        assertThat(e).isExactlyInstanceOf(RedisException.class);
        assertThat(e.getCause()).isSameAs(closed);
        assertThat(e.getMessage()).doesNotContain("disconnected");
        assertThat(unavailability(e)).isEqualTo("RedisException(StacklessClosedChannelException)");
    }

    @Test
    void nettySubclassOneLevelDeeperIsUnavailable() {
        RedisException e = new RedisException("write failed", new IllegalStateException(closedChannelWriteFailure()));
        assertThat(unavailability(e)).isEqualTo("RedisException(StacklessClosedChannelException)");
    }

    @Test
    void closedChannelWithItsOwnCauseIsUnavailable() {
        // netty passes the cause that closed the channel to the exception of a later write (initCause), so the
        // closed-channel exception need not be the root cause.
        Throwable closed = new ClosedChannelException().initCause(new IOException("Broken pipe"));
        assertThat(unavailability(new RedisException(closed))).isEqualTo("RedisException(ClosedChannelException)");
        Throwable netty = StacklessClosedChannelException
                .newInstance(AbstractChannel.class, "write(Object, ChannelPromise)")
                .initCause(new IOException("Connection reset by peer"));
        assertThat(unavailability(new RedisException(netty)))
                .isEqualTo("RedisException(StacklessClosedChannelException)");
        // A reset as the JDK reports it may be that cause: the closed channel still counts.
        Throwable afterReset = new ClosedChannelException().initCause(new SocketException("Connection reset"));
        assertThat(unavailability(new RedisException(afterReset))).isEqualTo("RedisException(ClosedChannelException)");
        // With two closed-channel exceptions in the chain, the event names the first one.
        Throwable twice = StacklessClosedChannelException
                .newInstance(AbstractChannel.class, "write(Object, ChannelPromise)")
                .initCause(new ClosedChannelException());
        assertThat(unavailability(new RedisException(twice)))
                .isEqualTo("RedisException(StacklessClosedChannelException)");
    }

    @Test
    void subclassesAtAnyDepthAreUnavailable() {
        class LocalClosed extends ClosedChannelException {}
        final class LocalClosedAgain extends LocalClosed {}
        assertThat(unavailability(new RedisException(new LocalClosed()))).isEqualTo("RedisException(LocalClosed)");
        assertThat(unavailability(new RedisException(new LocalClosedAgain())))
                .isEqualTo("RedisException(LocalClosedAgain)");
        // The JDK's own indirect subclass: ClosedByInterruptException extends AsynchronousCloseException.
        assertThat(ClosedByInterruptException.class.getSuperclass()).isNotEqualTo(ClosedChannelException.class);
        assertThat(unavailability(new RedisException(new ClosedByInterruptException())))
                .isEqualTo("RedisException(ClosedByInterruptException)");
    }

    @Test
    void existingFormsStayUnavailableWithTheirOldText() {
        RedisConnectionException connect = new RedisConnectionException("Unable to connect to 127.0.0.1:1");
        RedisCommandTimeoutException timeout = new RedisCommandTimeoutException("Command timed out after 1 second(s)");
        RedisException disconnected = new RedisException("Connection disconnected");
        // Samples.poll catches RedisException only, so these must be RedisExceptions to reach the classification.
        assertThat(connect).isInstanceOf(RedisException.class);
        assertThat(timeout).isInstanceOf(RedisException.class);
        assertThat(unavailability(connect)).isEqualTo("RedisConnectionException");
        assertThat(unavailability(timeout)).isEqualTo("RedisCommandTimeoutException");
        assertThat(unavailability(disconnected)).isEqualTo("Connection disconnected");
        // The event text of that form is the message itself.
        assertThat(unavailability(new RedisException("Command interrupted: disconnected")))
                .isEqualTo("Command interrupted: disconnected");
        // The class decides for the first two forms, whatever the cause, and a subclass reports its own name.
        assertThat(unavailability(new RedisConnectionException("x", new IllegalStateException())))
                .isEqualTo("RedisConnectionException");
        final class LocalConnectFailure extends RedisConnectionException {
            LocalConnectFailure() {
                super("x");
            }
        }
        assertThat(unavailability(new LocalConnectFailure())).isEqualTo("LocalConnectFailure");
        // The third form needs "disconnected" anywhere in the message, in that case.
        assertThat(unavailability(new RedisException("Connection disconnected while reading")))
                .isEqualTo("Connection disconnected while reading");
        assertThat(unavailability(new RedisException("Connection Disconnected"))).isNull();
    }

    @Test
    void overlappingFormsKeepTheirOldText() {
        // Before the closed-channel form, the class came first, then the message; both still win over the cause.
        assertThat(unavailability(new RedisConnectionException("Connection disconnected")))
                .isEqualTo("RedisConnectionException");
        assertThat(unavailability(new RedisCommandTimeoutException("Command disconnected")))
                .isEqualTo("RedisCommandTimeoutException");
        assertThat(unavailability(new RedisConnectionException("x", new ClosedChannelException())))
                .isEqualTo("RedisConnectionException");
        assertThat(unavailability(new RedisCommandTimeoutException(new ClosedChannelException())))
                .isEqualTo("RedisCommandTimeoutException");
        assertThat(unavailability(new RedisException("Connection disconnected", new ClosedChannelException())))
                .isEqualTo("Connection disconnected");
    }

    @Test
    void errReplyFailsTheObserver() {
        assertThat(unavailability(new RedisCommandExecutionException("ERR unknown command 'CLIENT'"))).isNull();
        assertThat(unavailability(new RedisException("ERR syntax error"))).isNull();
    }

    @Test
    void unrelatedCauseFailsTheObserver() {
        assertThat(unavailability(new RedisException(new IllegalStateException("decoder state")))).isNull();
        assertThat(unavailability(new RedisException("read failed", new IOException("Connection reset by peer"))))
                .isNull();
        // A reset as the JDK reports it, and a closed TLS engine: I/O failures, but not ClosedChannelExceptions.
        assertThat(unavailability(new RedisException(new SocketException("Connection reset")))).isNull();
        assertThat(unavailability(new RedisException(new SslClosedEngineException("SSLEngine closed")))).isNull();
        assertThat(unavailability(new RedisException((String) null))).isNull();
        // Other I/O and channel failures, with or without a message, are not closed channels either.
        assertThat(unavailability(new RedisException(new EOFException()))).isNull();
        assertThat(unavailability(new RedisException(new IOException()))).isNull();
        assertThat(unavailability(new RedisException(new IOException("Channel closed")))).isNull();
        assertThat(unavailability(new RedisException(new ChannelException("x")))).isNull();
    }

    @Test
    void otherConnectionFailuresFailTheObserver() {
        // Lettuce's other messages for a command on a connection it has closed: still not outage forms.
        assertThat(unavailability(new RedisException("Connection is closed"))).isNull();
        assertThat(unavailability(new RedisException("Connection closed"))).isNull();
        // An interrupted wait ("Command interrupted") is not an outage either.
        assertThat(unavailability(new RedisCommandInterruptedException(new InterruptedException()))).isNull();
        // An earlier form as the cause of a plain RedisException does not make that exception one of them.
        assertThat(unavailability(new RedisException("x", new RedisConnectionException("Unable to connect")))).isNull();
        assertThat(unavailability(new RedisException("x", new RedisCommandTimeoutException("timed out")))).isNull();
        assertThat(unavailability(new RedisException("x", new RedisException("Connection disconnected")))).isNull();
    }

    @Test
    void closedChannelOnlyInSuppressedFailsTheObserver() {
        RedisException suppressedHere = new RedisException("ERR syntax error");
        suppressedHere.addSuppressed(new ClosedChannelException());
        assertThat(unavailability(suppressedHere)).isNull();
        IOException cause = new IOException("read failed");
        cause.addSuppressed(new ClosedChannelException());
        assertThat(unavailability(new RedisException(cause))).isNull();
    }

    @Test
    void otherClosedExceptionFailsTheObserver() {
        // Only ClosedChannelException and its subclasses count, not other exceptions named "Closed...".
        assertThat(new ClosedSelectorException()).isNotInstanceOf(ClosedChannelException.class);
        assertThat(unavailability(new RedisException(new ClosedSelectorException()))).isNull();
    }

    @Test
    void nonRedisExceptionFailsTheObserver() {
        assertThat(unavailability(new RuntimeException("observer bug"))).isNull();
        assertThat(unavailability(new RuntimeException("Connection disconnected"))).isNull();
        // Only a RedisException is classified by its cause.
        assertThat(unavailability(new RuntimeException(new ClosedChannelException()))).isNull();
        assertThat(unavailability(new IllegalStateException(closedChannelWriteFailure()))).isNull();
    }

    @Test
    void causeCycleEnds() {
        IllegalStateException a = new IllegalStateException("a");
        IllegalStateException b = new IllegalStateException("b", a);
        a.initCause(b);
        // Preemptive, so that a walk that never ends fails here instead of stalling the build.
        RedisException cycle = new RedisException("cycle", a);
        assertThat(assertTimeoutPreemptively(Duration.ofSeconds(5), () -> unavailability(cycle))).isNull();
        // A cycle below a first cause that is not part of it.
        IllegalStateException c = new IllegalStateException("c");
        IllegalStateException d = new IllegalStateException("d", c);
        c.initCause(d);
        RedisException below = new RedisException("cycle", new IllegalStateException("first", c));
        assertThat(assertTimeoutPreemptively(Duration.ofSeconds(5), () -> unavailability(below))).isNull();
        // A cycle of three.
        IllegalStateException x = new IllegalStateException("x");
        IllegalStateException y = new IllegalStateException("y", x);
        IllegalStateException z = new IllegalStateException("z", y);
        x.initCause(z);
        RedisException three = new RedisException("cycle", x);
        assertThat(assertTimeoutPreemptively(Duration.ofSeconds(5), () -> unavailability(three))).isNull();
    }

    @Test
    void notConnectedRejectionIsUnavailable() {
        RedisException rejected = new RedisException("Currently not connected. Commands are rejected.");
        assertThat(unavailability(rejected)).isEqualTo("Currently not connected. Commands are rejected.");
        // A longer or differently cased message is not that shape.
        assertThat(unavailability(new RedisException("Currently not connected"))).isNull();
        assertThat(unavailability(new RedisException("currently not connected. Commands are rejected."))).isNull();
    }

    @Test
    void nativeResetIsUnavailable() throws Exception {
        IOException reset = nativeIo("read(..) failed with error(-104): Connection reset by peer");
        assertThat(reset.getClass().getName()).isEqualTo("io.netty.channel.unix.Errors$NativeIoException");
        assertThat(unavailability(new RedisException("read failed", reset)))
                .isEqualTo("RedisException(NativeIoException)");
        IOException deeper = new IOException("wrapped", reset);
        assertThat(unavailability(new RedisException(deeper))).isEqualTo("RedisException(NativeIoException)");
        // The same words on a plain IOException, and a native failure that is not a reset, still fail the observer.
        assertThat(unavailability(new RedisException(new IOException("Connection reset by peer")))).isNull();
        assertThat(unavailability(new RedisException(nativeIo("write(..) failed with error(-32): Broken pipe"))))
                .isNull();
        RedisException suppressed = new RedisException("ERR syntax error");
        suppressed.addSuppressed(reset);
        assertThat(unavailability(suppressed)).isNull();
    }

    @Test
    void outageOutsideARestartWindowFailsTheObserver() throws Exception {
        long open = 1_000L;
        long close = 2_000L;
        java.util.List<long[]> windows = java.util.List.of(new long[] {open, close});
        RedisException rejected = new RedisException("Currently not connected. Commands are rejected.");
        RedisException closed = new RedisException(new ClosedChannelException());
        RedisException reset = new RedisException(nativeIo("recvAddress(..) failed: Connection reset by peer"));
        assertThat(RedisReconnectIT.Samples.acceptedOutage(rejected, open, windows))
                .isEqualTo("Currently not connected. Commands are rejected.");
        assertThat(RedisReconnectIT.Samples.acceptedOutage(closed, close, windows))
                .isEqualTo("RedisException(ClosedChannelException)");
        assertThat(RedisReconnectIT.Samples.acceptedOutage(reset, 1_500L, windows))
                .isEqualTo("RedisException(NativeIoException)");
        assertThat(RedisReconnectIT.Samples.acceptedOutage(rejected, open - 1, windows)).isNull();
        assertThat(RedisReconnectIT.Samples.acceptedOutage(closed, close + 1, windows)).isNull();
        assertThat(RedisReconnectIT.Samples.acceptedOutage(reset, 1_500L, java.util.List.of())).isNull();
        // An unrelated failure inside the window still fails the observer.
        assertThat(RedisReconnectIT.Samples.acceptedOutage(
                new RedisException("ERR syntax error"), 1_500L, windows)).isNull();
        assertThat(RedisReconnectIT.Samples.acceptedOutage(
                new RedisException(new IOException("Connection reset by peer")), 1_500L, windows)).isNull();
        assertThat(RedisReconnectIT.Samples.acceptedOutage(
                new RedisException("Connection is closed"), 1_500L, windows)).isNull();
    }

    /** A real {@code NativeIoException} without loading the epoll JNI library. The constructor calls that library. */
    private static IOException nativeIo(String detail) throws Exception {
        Class<?> type = Class.forName("io.netty.channel.unix.Errors$NativeIoException");
        java.lang.reflect.Field unsafeField = sun.misc.Unsafe.class.getDeclaredField("theUnsafe");
        unsafeField.setAccessible(true);
        sun.misc.Unsafe unsafe = (sun.misc.Unsafe) unsafeField.get(null);
        Object instance = unsafe.allocateInstance(type);
        java.lang.reflect.Field message = Throwable.class.getDeclaredField("detailMessage");
        unsafe.putObject(instance, unsafe.objectFieldOffset(message), detail);
        return (IOException) instance;
    }
}
