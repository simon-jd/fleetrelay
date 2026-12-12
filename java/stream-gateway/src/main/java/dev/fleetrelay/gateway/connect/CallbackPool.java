package dev.fleetrelay.gateway.connect;

import dev.fleetrelay.runtime.Ctx;
import io.netty.bootstrap.Bootstrap;
import io.netty.buffer.Unpooled;
import io.netty.channel.Channel;
import io.netty.channel.ChannelHandlerContext;
import io.netty.channel.ChannelInitializer;
import io.netty.channel.ChannelOption;
import io.netty.channel.EventLoop;
import io.netty.channel.MultiThreadIoEventLoopGroup;
import io.netty.channel.SimpleChannelInboundHandler;
import io.netty.channel.nio.NioIoHandler;
import io.netty.channel.socket.nio.NioDatagramChannel;
import io.netty.channel.socket.nio.NioSocketChannel;
import io.netty.handler.codec.http.DefaultFullHttpRequest;
import io.netty.handler.codec.http.HttpClientCodec;
import io.netty.handler.codec.http.HttpContent;
import io.netty.handler.codec.http.HttpHeaderNames;
import io.netty.handler.codec.http.HttpMethod;
import io.netty.handler.codec.http.HttpObject;
import io.netty.handler.codec.http.HttpResponse;
import io.netty.handler.codec.http.HttpUtil;
import io.netty.handler.codec.http.HttpVersion;
import io.netty.handler.codec.http.LastHttpContent;
import io.netty.handler.ssl.SslHandler;
import io.netty.resolver.dns.DnsAddressResolverGroup;
import io.netty.resolver.dns.DnsNameResolverBuilder;
import io.netty.util.concurrent.Future;
import io.netty.util.concurrent.ScheduledFuture;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;
import java.util.function.Supplier;
import javax.net.ssl.SSLContext;

/** Per-gateway HTTP/1.1 connections for the two bounded, bodyless-result callbacks. */
final class CallbackPool implements AutoCloseable {
    private static final int MAX_IDLE = 8;
    private static final int ERROR_BYTES = 4096;

    private final MultiThreadIoEventLoopGroup group = new MultiThreadIoEventLoopGroup(
            1, Thread.ofPlatform().name("callback-io").factory(), NioIoHandler.newFactory());
    private final EventLoop loop = group.next();
    // At most 30 s of name caching, as the JDK's own lookup on the other path. A record's TTL can be much longer.
    private final DnsAddressResolverGroup resolver = new DnsAddressResolverGroup(new DnsNameResolverBuilder()
            .channelType(NioDatagramChannel.class).socketChannelType(NioSocketChannel.class).ttl(0, 30));
    // Only the event loop mutates either collection or a connection's lease.
    private final ArrayDeque<Connection> idle = new ArrayDeque<>();
    private final Set<Connection> open = new HashSet<>();
    private final Consumer<Supplier<Future<?>>> dispatchCancel;
    private final Runnable returnedToIdle;
    private final AtomicBoolean closed = new AtomicBoolean();

    CallbackPool() {
        this(Supplier::get, () -> {});
    }

    CallbackPool(Consumer<Supplier<Future<?>>> dispatchCancel, Runnable returnedToIdle) {
        this.dispatchCancel = dispatchCancel;
        this.returnedToIdle = returnedToIdle;
    }

    void post(Ctx deadline, String url, String token, byte[] json) {
        var exchange = new Exchange(deadline, URI.create(url), token, json);
        deadline.addListener(() -> dispatchCancel.accept(exchange::cancel));
        try {
            deadline.call(() -> {
                loop.execute(exchange::start);
                try {
                    exchange.result.get();
                } catch (ExecutionException failure) {
                    if (failure.getCause() instanceof Exception cause) throw cause;
                    throw failure;
                }
                return null;
            });
        } catch (RuntimeException failure) {
            // A cancellation racing a completed final 2xx header can only affect connection reuse.
            if (!exchange.successHeaders) throw failure;
        }
    }

    private record Origin(String scheme, String host, int port) {
        Origin(URI uri) {
            this(uri.getScheme().toLowerCase(java.util.Locale.ROOT), uri.getHost(),
                    uri.getPort() >= 0 ? uri.getPort() : "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80);
            if (host == null || !(scheme.equals("http") || scheme.equals("https"))) {
                throw new IllegalArgumentException("invalid control-api URL");
            }
        }

        String hostHeader() {
            return port == (scheme.equals("https") ? 443 : 80) ? host : host + ":" + port;
        }
    }

    private final class Exchange {
        final Ctx deadline;
        final URI uri;
        final Origin origin;
        final String token;
        final byte[] json;
        final CompletableFuture<Void> result = new CompletableFuture<>();
        volatile boolean successHeaders;

        Connection connection;
        HttpResponse response;
        boolean keepAlive;
        final ByteArrayOutputStream errorBody = new ByteArrayOutputStream();
        ScheduledFuture<?> drain;

        Exchange(Ctx deadline, URI uri, String token, byte[] json) {
            this.deadline = deadline;
            this.uri = uri;
            this.origin = new Origin(uri);
            this.token = token;
            this.json = json;
        }

        void start() {
            try {
                if (closed.get() || deadline.isDone() || result.isDone()) {
                    finish(false, new IOException("callback closed"));
                    return;
                }
                for (var it = idle.iterator(); it.hasNext();) {
                    Connection candidate = it.next();
                    if (candidate.origin.equals(origin) && candidate.channel.isActive()) {
                        it.remove();
                        connection = candidate;
                        connection.lease = this;
                        send();
                        return;
                    }
                }
                connection = new Connection(origin);
                connection.lease = this;
                open.add(connection);
                connection.connect(this);
            } catch (RuntimeException failure) {
                finish(false, failure);
            }
        }

        void send() {
            if (connection.lease != this) return;
            if (deadline.isDone()) {
                finish(false, new IOException("callback canceled"));
                return;
            }
            try {
                String path = uri.getRawPath();
                if (path.isEmpty()) path = "/";
                if (uri.getRawQuery() != null) path += "?" + uri.getRawQuery();
                var request = new DefaultFullHttpRequest(HttpVersion.HTTP_1_1, HttpMethod.POST, path,
                        Unpooled.wrappedBuffer(json));
                try {
                    var headers = request.headers();
                    headers.set(HttpHeaderNames.HOST, origin.hostHeader());
                    String agent = System.getProperty("http.agent");
                    String java = "Java/" + System.getProperty("java.version");
                    headers.set(HttpHeaderNames.USER_AGENT, agent == null ? java : agent + " " + java);
                    headers.set(HttpHeaderNames.ACCEPT, "*/*"); // as HttpURLConnection sends on JDK 25
                    headers.set(HttpHeaderNames.CONTENT_TYPE, "application/json");
                    headers.set("X-FleetRelay-Internal-Token", token);
                    HttpUtil.setContentLength(request, json.length);
                } catch (RuntimeException failure) {
                    request.release();
                    throw failure;
                }
                connection.channel.writeAndFlush(request).addListener(write -> {
                    if (!write.isSuccess() && connection.lease == this) finish(false, write.cause());
                });
            } catch (RuntimeException failure) {
                finish(false, failure);
            }
        }

        Future<?> cancel() {
            // Shutdown takes ownership of all outstanding exchanges before stopping the loop.
            if (closed.get()) return loop.newSucceededFuture(null);
            try {
                return loop.submit(() -> {
                    if (connection == null || connection.lease == this) {
                        finish(false, new IOException("callback canceled"));
                    }
                });
            } catch (java.util.concurrent.RejectedExecutionException stopped) {
                if (closed.get()) return loop.newSucceededFuture(null);
                throw stopped;
            }
        }

        void read(HttpObject message) {
            if (!message.decoderResult().isSuccess()) {
                finish(false, message.decoderResult().cause());
                return;
            }
            if (message instanceof HttpResponse head) {
                int code = head.status().code();
                if (code >= 100 && code < 200 && code != 101) return;
                if (deadline.isDone()) {
                    finish(false, new IOException("callback canceled"));
                    return;
                }
                response = head;
                keepAlive = HttpUtil.isKeepAlive(head) && code != 101;
                successHeaders = code / 100 == 2;
                if (successHeaders) {
                    // Give a fragmented body a chance to reach its boundary. A slow or unframed body
                    // is only cleanup; the caller already has a successful response.
                    drain = loop.schedule(() -> result.complete(null), 50, TimeUnit.MILLISECONDS);
                } else if (code < 400) {
                    // HttpURLConnection.getErrorStream() is null for redirects.
                    finish(false, statusError());
                    return;
                }
            }
            if (message instanceof HttpContent part && response != null) {
                if (!successHeaders) {
                    int length = Math.min(ERROR_BYTES + 1 - errorBody.size(), part.content().readableBytes());
                    if (length > 0) {
                        byte[] bytes = new byte[length];
                        part.content().readBytes(bytes);
                        errorBody.writeBytes(bytes);
                    }
                    if (errorBody.size() > ERROR_BYTES) {
                        finish(false, statusError());
                        return;
                    }
                }
                if (part instanceof LastHttpContent) finish(keepAlive, successHeaders ? null : statusError());
            }
        }

        private ControlClient.ControlCallException statusError() {
            byte[] bytes = errorBody.toByteArray();
            String body = new String(bytes, 0, Math.min(bytes.length, ERROR_BYTES), StandardCharsets.UTF_8);
            return new ControlClient.ControlCallException("control-api " + response.status().code() + " "
                    + response.status().reasonPhrase() + ": " + ControlClient.trimSpace(body));
        }

        void finish(boolean reusable, Throwable failure) {
            if (drain != null) drain.cancel(false);
            if (connection != null && connection.lease == this) {
                connection.lease = null;
                if (reusable && !closed.get() && connection.channel.isActive() && idle.size() < MAX_IDLE) {
                    idle.addFirst(connection);
                    returnedToIdle.run();
                } else {
                    connection.discard();
                }
            }
            if (successHeaders || failure == null) result.complete(null);
            else result.completeExceptionally(failure);
        }
    }

    private final class Connection extends SimpleChannelInboundHandler<HttpObject> {
        final Origin origin;
        Channel channel;
        Exchange lease;

        Connection(Origin origin) {
            this.origin = origin;
        }

        void connect(Exchange owner) {
            var bootstrap = new Bootstrap().group(loop).channel(NioSocketChannel.class).resolver(resolver)
                    .option(ChannelOption.TCP_NODELAY, true)
                    .handler(new ChannelInitializer<NioSocketChannel>() {
                        @Override
                        protected void initChannel(NioSocketChannel ch) throws Exception {
                            if (origin.scheme.equals("https")) {
                                var engine = SSLContext.getDefault().createSSLEngine(origin.host, origin.port);
                                engine.setUseClientMode(true);
                                var params = engine.getSSLParameters();
                                params.setEndpointIdentificationAlgorithm("HTTPS");
                                engine.setSSLParameters(params);
                                ch.pipeline().addLast(new SslHandler(engine));
                            }
                            ch.pipeline().addLast(new HttpClientCodec(), Connection.this);
                        }
                    });
            var connecting = bootstrap.connect(origin.host, origin.port);
            channel = connecting.channel();
            connecting.addListener(connected -> {
                if (lease != owner) return;
                if (connected.isSuccess()) owner.send();
                else owner.finish(false, connected.cause());
            });
        }

        @Override
        protected void channelRead0(ChannelHandlerContext context, HttpObject message) {
            if (lease == null) discard();
            else lease.read(message);
        }

        @Override
        public void channelInactive(ChannelHandlerContext context) {
            if (lease != null) lease.finish(false, new IOException("EOF"));
            idle.remove(this);
            open.remove(this);
        }

        @Override
        public void exceptionCaught(ChannelHandlerContext context, Throwable error) {
            if (lease != null) lease.finish(false, error);
            else discard();
        }

        void discard() {
            open.remove(this);
            idle.remove(this);
            if (channel != null) channel.close();
        }
    }

    @Override
    public void close() {
        if (!closed.compareAndSet(false, true)) {
            group.terminationFuture().syncUninterruptibly();
            return;
        }
        try {
            loop.submit(() -> {
                for (Connection c : Set.copyOf(open)) {
                    if (c.lease != null) c.lease.finish(false, new IOException("callback pool closed"));
                    else c.discard();
                }
                resolver.close();
            }).syncUninterruptibly();
        } finally {
            group.shutdownGracefully(0, 3, TimeUnit.SECONDS).syncUninterruptibly();
        }
    }
}
