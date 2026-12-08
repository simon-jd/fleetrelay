package dev.fleetrelay.fixture;

import java.lang.reflect.Proxy;
import java.util.function.Supplier;

import org.example.fixturelib.FixtureLib;

/**
 * A minimal application for the class-load record's fixture logs: it loads classes from the application jar (this
 * class, a nested class, a helper), from a library jar on the manifest class path, a lambda and a dynamic proxy
 * (generated classes) and JDK classes, then exits 0.
 */
public final class ClassLoadFixture {
    private ClassLoadFixture() {
    }

    static final class Nested {
        int value() {
            return 2;
        }
    }

    public static void main(String[] args) {
        Supplier<String> lambda = () -> "lambda";
        Runnable proxy = (Runnable) Proxy.newProxyInstance(ClassLoadFixture.class.getClassLoader(),
                new Class<?>[] {Runnable.class}, (self, method, arguments) -> null);
        proxy.run();
        int total = new Nested().value() + Helper.count() + FixtureLib.answer() + lambda.get().length();
        System.out.println("class-load fixture " + total);
    }
}
