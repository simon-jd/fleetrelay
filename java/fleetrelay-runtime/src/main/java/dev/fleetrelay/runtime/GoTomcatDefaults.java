package dev.fleetrelay.runtime;

import org.apache.catalina.Context;
import org.apache.catalina.connector.Connector;
import org.apache.catalina.valves.ErrorReportValve;
import org.apache.coyote.ProtocolHandler;
import org.apache.coyote.http11.AbstractHttp11Protocol;

/**
 * Connector values Go's {@code http.Server} uses: the values control-api sets in
 * {@code ControlApiApplication.listenCustomizer} plus {@code server.tomcat.max-keep-alive-requests=-1} from its
 * {@code application.properties}. The dispatcher and the stream-gateway opt in. control-api keeps its own copy and
 * does not call this class. {@code maxTrailerSize} stays Tomcat's 8192, as on control-api (D-27).
 *
 * <p>The request-head limit is 64 KiB (P2-3 AM11), not Go's 1 MiB. Tomcat allocates the head buffer in every
 * processor, so a larger limit is not set here.
 *
 * <p>Test switch {@value #PHASE2_PROPERTY}: when {@code true}, {@link #customize} changes nothing, which is the
 * phase-2 connector (plus whatever the service already set, such as the gateway's keep-alive header removal).
 */
public final class GoTomcatDefaults {

    /** JVM system property. Set only by tests that reproduce the phase-2 connector. */
    public static final String PHASE2_PROPERTY = "fleetrelay.http.phase2";

    /** Every character Tomcat can relax in a request target. Go accepts all of them. */
    public static final String RELAXED_CHARS = "\"<>[\\]^`{|}";

    /** AM11. Measured on control-api: a head of this many bytes is served, one byte more is Tomcat's 400. */
    public static final int HEADER_LIMIT = 65536;

    /**
     * Chunk-extension limit, control-api's {@code MAX_EXTENSION_SIZE}. Tomcat counts it with the ';'; Go rejects a
     * chunk-size line of 4095 bytes or more without its CRLF, so a 2-hex-digit size line ends where Go's does. A
     * 1-hex-digit size line is rejected one byte early: at 4094 bytes Go serves the request and Tomcat answers 400 and
     * closes (D-10, pinned by the HTTP-defaults differential tests as {@code chunk-ext-4094}). Tomcat's default is 8192.
     */
    public static final int MAX_EXTENSION_SIZE = 4092;

    private GoTomcatDefaults() {}

    /** Phase-2 connector: the new settings stay off. */
    public static boolean phase2() {
        return Boolean.parseBoolean(System.getProperty(PHASE2_PROPERTY, "false"));
    }

    /**
     * HEAD keeps the Content-Length of the discarded body. Off in phase 2, where {@code GoMuxFilter} leaves it unset.
     */
    public static boolean keepHeadLength() {
        return !phase2();
    }

    /**
     * The error page Spring Boot installs for control-api and the stream-gateway: Tomcat's 400 page without the
     * exception report and without the server version. The dispatcher builds its factory without Boot's customizers,
     * so it adds the same valve here. No-op when {@link #phase2()} is set.
     */
    public static void quietErrorPage(Context context) {
        if (phase2()) {
            return;
        }
        ErrorReportValve valve = new ErrorReportValve();
        valve.setShowServerInfo(false);
        valve.setShowReport(false);
        context.getParent().getPipeline().addValve(valve);
    }

    /** No-op when {@link #phase2()} is set. Otherwise the control-api connector values, within AM11. */
    public static void customize(Connector connector) {
        if (phase2()) {
            return;
        }
        connector.setAllowTrace(true);
        // Go routes %2F, %5C and a raw backslash. The mux decides on the request URI Tomcat reports.
        connector.setEncodedSolidusHandling("passthrough");
        connector.setEncodedReverseSolidusHandling("passthrough");
        connector.setAllowBackslash(true);
        // A percent-escape that is not UTF-8 is a path byte, not a 400. ISO-8859-1 decodes every byte.
        connector.setURIEncoding("ISO-8859-1");
        ProtocolHandler handler = connector.getProtocolHandler();
        if (handler instanceof AbstractHttp11Protocol<?> http11) {
            http11.setUseKeepAliveResponseHeader(false);
            http11.setMaxKeepAliveRequests(-1);
            http11.setConnectionTimeout(-1);
            http11.setKeepAliveTimeout(-1);
            http11.setMaxConnections(-1);
            http11.setMaxHeaderCount(-1);
            http11.setMaxHttpRequestHeaderSize(HEADER_LIMIT);
            http11.setRelaxedPathChars(RELAXED_CHARS);
            http11.setRelaxedQueryChars(RELAXED_CHARS);
            // Go sends 100 Continue when the handler reads the body, not when the head arrives.
            http11.setContinueResponseTiming("onRead");
            http11.setMaxExtensionSize(MAX_EXTENSION_SIZE);
        }
    }
}
