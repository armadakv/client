/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import io.armadakv.core.Client;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.WatchEvent;
import io.armadakv.core.api.WatchResponse;
import io.armadakv.core.options.WatchOption;
import io.armadakv.test.Armada;
import io.armadakv.test.ArmadaCluster;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.netty.shaded.io.grpc.netty.NegotiationType;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import org.testcontainers.DockerClientFactory;

import java.net.URI;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

@Timeout(120)
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class WatchIntegrationTest {

    private static final ByteSequence TABLE = ByteSequence.fromUtf8String("watch-it");

    private ArmadaCluster cluster;
    private Client client;

    @BeforeAll
    void setUp() throws Exception {
        Assumptions.assumeTrue(DockerClientFactory.instance().isDockerAvailable(), "docker unavailable");

        cluster = Armada.builder()
                .withNodes(1)
                .withMountedDataDirectory(false)
                .build();
        cluster.start();

        URI endpoint = cluster.clientEndpoints().get(0);
        client = Client.builder()
                .negotiationType(NegotiationType.PLAINTEXT)
                .target("http://" + endpoint.getHost() + ":" + endpoint.getPort())
                .build();
        waitUntilReady();
        client.getTablesClient().createTable(TABLE.toString());
    }

    @AfterAll
    void tearDown() throws Exception {
        if (client != null) {
            client.close();
        }
        if (cluster != null) {
            cluster.close();
        }
    }

    @Test
    void replaysHistoryAndStreamsLiveEvents() {
        var kv = client.getKVClient();
        long first = kv.put(TABLE, key("p/a"), value("1")).header().getRevision();
        kv.put(TABLE, key("p/b"), value("2"));
        kv.put(TABLE, key("other"), value("x"));

        var option = WatchOption.builder().isPrefix(true).withStartRevision(first).withPrevKV().build();
        try (var watcher = client.getWatchClient().watch(TABLE, key("p/"), option)) {
            var events = take(watcher, 2);
            assertThat(events).extracting(e -> e.kv().key().toString()).containsExactly("p/a", "p/b");
            assertThat(events.get(0).kv().modRevision()).isEqualTo(first);
            assertThat(kv.get(TABLE, key("p/b")).kvs()).containsExactly(events.get(1).kv());

            kv.delete(TABLE, key("p/a"));
            var deleted = take(watcher, 1).get(0);
            assertThat(deleted.type()).isEqualTo(WatchEvent.EventType.DELETE);
            assertThat(deleted.kv().key().toString()).isEqualTo("p/a");
            assertThat(deleted.prevKv().value().toString()).isEqualTo("1");
        }
    }

    @Test
    void startNowWatchSeesOnlyNewEvents() throws Exception {
        var kv = client.getKVClient();
        kv.put(TABLE, key("now"), value("old"));
        try (var watcher = client.getWatchClient().watch(TABLE, key("now"))) {
            var putter = new Thread(() -> {
                try {
                    Thread.sleep(500);
                } catch (InterruptedException e) {
                    return;
                }
                kv.put(TABLE, key("now"), value("new"));
            });
            putter.start();
            var event = take(watcher, 1).get(0);
            assertThat(event.kv().value().toString()).isEqualTo("new");
            putter.join();
        }
    }

    private static List<WatchEvent> take(io.armadakv.core.Watch.Watcher watcher, int count) {
        var events = new ArrayList<WatchEvent>();
        while (events.size() < count) {
            WatchResponse response = watcher.next();
            events.addAll(response.events());
        }
        return events;
    }

    private static ByteSequence key(String key) {
        return ByteSequence.fromUtf8String(key);
    }

    private static ByteSequence value(String value) {
        return ByteSequence.fromUtf8String(value);
    }

    private void waitUntilReady() throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
        while (true) {
            try {
                client.getTablesClient().listTables();
                return;
            } catch (StatusRuntimeException e) {
                if (e.getStatus().getCode() != Status.Code.FAILED_PRECONDITION || System.nanoTime() > deadline) {
                    throw e;
                }
                Thread.sleep(500);
            }
        }
    }
}
