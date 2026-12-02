import com.sun.jdi.Bootstrap;
import com.sun.jdi.Location;
import com.sun.jdi.Method;
import com.sun.jdi.ReferenceType;
import com.sun.jdi.ThreadReference;
import com.sun.jdi.VMDisconnectedException;
import com.sun.jdi.VirtualMachine;
import com.sun.jdi.connect.AttachingConnector;
import com.sun.jdi.connect.Connector;
import com.sun.jdi.event.BreakpointEvent;
import com.sun.jdi.event.ClassPrepareEvent;
import com.sun.jdi.event.Event;
import com.sun.jdi.event.EventSet;
import com.sun.jdi.request.BreakpointRequest;
import com.sun.jdi.request.ClassPrepareRequest;
import com.sun.jdi.request.EventRequest;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Probe parent; not a test of the module. Launches RstChild under JDWP with a breakpoint on
 * SocketTube$InternalReadPublisher$InternalReadSubscription.resumeReadEvent, the call by which the client's reading
 * thread asks the selector to watch the socket after a read found nothing. At the first hit, mode "hold" suspends the
 * selector thread before the hitting thread goes on, so that registration is not applied: the socket is registered
 * with no selector when the server's bytes arrive and when the caller aborts. Mode "control" takes the same
 * breakpoint and suspends nothing. The selector thread is resumed when the child asks for it.
 *
 * <p>args: {@code classpath ALL|JSON hold|control now|await} (see RstChild for now and await).
 */
public class RegParent {
    static final String CLS = "jdk.internal.net.http.SocketTube$InternalReadPublisher$InternalReadSubscription";

    public static void main(String[] a) throws Exception {
        String cp = a[0], read = a[1];
        boolean hold = a[2].equals("hold");
        Process child = new ProcessBuilder(System.getProperty("java.home") + "/bin/java",
                "-agentlib:jdwp=transport=dt_socket,server=y,suspend=y,address=127.0.0.1:0",
                "-cp", cp, "dev.fleetrelay.it.RstChild", read, a[2], a[3])
                .redirectErrorStream(true).start();
        var childIn = new PrintWriter(new OutputStreamWriter(child.getOutputStream(), StandardCharsets.UTF_8), true);
        var port = new CompletableFuture<String>();
        var requestRead = new CountDownLatch(1);
        var resume = new CountDownLatch(1);
        Thread pump = Thread.ofPlatform().daemon().start(() -> {
            try (var r = new BufferedReader(new InputStreamReader(child.getInputStream(), StandardCharsets.UTF_8))) {
                for (String l; (l = r.readLine()) != null; ) {
                    System.out.println("  | " + l);
                    if (l.startsWith("Listening for transport dt_socket at address: ")) {
                        port.complete(l.substring(l.lastIndexOf(':') + 1).trim());
                    }
                    if (l.equals("REQUEST READ")) {
                        requestRead.countDown();
                    }
                    if (l.equals("RESUME")) {
                        resume.countDown();
                    }
                }
            } catch (IOException ignored) {
                // child gone
            }
        });
        AttachingConnector conn = Bootstrap.virtualMachineManager().attachingConnectors().stream()
                .filter(c -> c.transport().name().equals("dt_socket")).findFirst().orElseThrow();
        Map<String, Connector.Argument> args = conn.defaultArguments();
        args.get("hostname").setValue("127.0.0.1");
        args.get("port").setValue(port.get(20, TimeUnit.SECONDS));
        VirtualMachine vm = conn.attach(args);
        var erm = vm.eventRequestManager();
        ClassPrepareRequest cpr = erm.createClassPrepareRequest();
        cpr.addClassFilter(CLS);
        cpr.setSuspendPolicy(EventRequest.SUSPEND_ALL);
        cpr.enable();
        List<ThreadReference> held = new ArrayList<>();
        Thread events = Thread.ofPlatform().daemon().start(() -> {
            BreakpointRequest[] br = {null};
            try {
                while (true) {
                    EventSet es = vm.eventQueue().remove();
                    for (Event e : es) {
                        if (e instanceof ClassPrepareEvent cpe) {
                            ReferenceType t = cpe.referenceType();
                            for (Method m : t.methodsByName("resumeReadEvent")) {
                                Location loc = m.location();
                                br[0] = erm.createBreakpointRequest(loc);
                                br[0].setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
                                br[0].enable();
                                System.out.println("PARENT breakpoint set at " + loc);
                            }
                        } else if (e instanceof BreakpointEvent be) {
                            System.out.println("PARENT resumeReadEvent hit on thread " + be.thread().name());
                            br[0].disable();
                            if (hold) {
                                for (ThreadReference t : vm.allThreads()) {
                                    if (t.name().contains("SelectorManager")) {
                                        t.suspend();
                                        held.add(t);
                                        System.out.println("PARENT suspended thread " + t.name()
                                                + " before the read registration is applied");
                                    }
                                }
                            } else {
                                System.out.println("PARENT control: nothing suspended");
                            }
                        }
                    }
                    es.resume();
                }
            } catch (VMDisconnectedException | InterruptedException gone) {
                // done
            }
        });
        vm.resume();
        if (!requestRead.await(20, TimeUnit.SECONDS)) {
            System.out.println("PARENT child never read the request");
        }
        childIn.println("GO");
        if (!resume.await(20, TimeUnit.SECONDS)) {
            System.out.println("PARENT child never asked to resume");
        }
        for (ThreadReference t : held) {
            t.resume();
            System.out.println("PARENT resumed thread " + t.name());
        }
        childIn.println("RESUMED");
        child.waitFor(20, TimeUnit.SECONDS);
        pump.join(2000);
        System.out.println("PARENT child exit " + (child.isAlive() ? "still running" : child.exitValue()));
        if (child.isAlive()) {
            child.destroyForcibly();
        }
        events.join(2000);
    }
}
