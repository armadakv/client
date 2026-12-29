/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import io.armadakv.core.Client;
import io.armadakv.core.CompactedException;
import io.armadakv.core.WatchException;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.TableInfo;
import io.armadakv.core.api.TxnResponse;
import io.armadakv.core.api.WatchEvent;
import io.armadakv.core.api.op.Cmp;
import io.armadakv.core.api.op.CmpTarget;
import io.armadakv.core.api.op.Op;
import io.armadakv.core.options.GetOption;
import io.armadakv.core.options.OptionsUtil;
import io.armadakv.core.options.WatchOption;
import io.armadakv.test.Armada;
import io.armadakv.test.ArmadaCluster;
import io.armadakv.test.ArmadaContainer;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.netty.shaded.io.grpc.netty.NegotiationType;
import io.grpc.testing.TlsTesting;
import nl.altindag.ssl.SSLFactory;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.Network;
import org.testcontainers.images.builder.Transferable;
import tools.jackson.databind.json.JsonMapper;

import javax.net.ssl.SSLException;
import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CoreBlackboxConformanceTest {

    private static final String DEFAULT_IMAGE = "ghcr.io/armadakv/armada:v0.5.0";

    private BlackboxFixture fixture;
    private ArmadaCluster cluster;
    private Client client;
    private String image;

    @BeforeAll
    void setUp() throws IOException, SSLException {
        Assumptions.assumeTrue("1".equals(System.getenv("ARMADA_BLACKBOX")), "black-box conformance disabled");
        Assumptions.assumeTrue(DockerClientFactory.instance().isDockerAvailable(), "docker unavailable");

        fixture = BlackboxFixture.load();
        image = System.getenv("ARMADA_IMAGE");
        if (image == null || image.isBlank()) {
            image = fixture.image() != null && !fixture.image().isBlank() ? fixture.image() : DEFAULT_IMAGE;
        }

        cluster = Armada.builder()
                .withNodes(1)
                .withMountedDataDirectory(false)
                .withImage(image)
                .build();
        cluster.start();

        URI endpoint = cluster.clientEndpoints().get(0);
        // An http:// target connects in plaintext without an explicit negotiation type.
        client = Client.builder()
                .target("http://" + endpoint.getHost() + ":" + endpoint.getPort())
                .build();

        waitUntilReady(client);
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
    void httpTargetConnectsInPlaintextByDefault() throws Exception {
        URI endpoint = cluster.clientEndpoints().get(0);
        try (Client plaintext = Client.builder()
                .target("http://" + endpoint.getHost() + ":" + endpoint.getPort())
                .build()) {
            assertThat(plaintext.getClusterClient().memberList().members()).isNotEmpty();
        }
    }

    @Test
    void explicitNegotiationTypeOverridesHttpTarget() throws Exception {
        URI endpoint = cluster.clientEndpoints().get(0);
        try (Client tls = Client.builder()
                .target("http://" + endpoint.getHost() + ":" + endpoint.getPort())
                .negotiationType(NegotiationType.TLS)
                .build()) {
            assertThat(catchThrowable(() -> tls.getClusterClient().memberList()))
                    .isInstanceOf(StatusRuntimeException.class);
        }
    }

    @Test
    void limitedGetReportsMore() {
        var scenario = fixture.scenarios().iteratePrefix();
        String table = scenario.table() + "-more";
        createTable(table);
        seedTable(table, scenario.seed());

        var limited = client.getKVClient().get(bytes(table), bytes(scenario.prefix()),
                GetOption.builder().isPrefix(true).withLimit(1).build());
        assertThat(limited.kvs()).hasSize(1);
        assertThat(limited.more()).isTrue();

        var all = client.getKVClient().get(bytes(table), bytes(scenario.prefix()), GetOption.builder().isPrefix(true).build());
        assertThat(all.kvs()).hasSize(scenario.expectedKeys().size());
        assertThat(all.more()).isFalse();
    }

    @Test
    void tableLifecycleScenario() {
        var scenario = fixture.scenarios().tableLifecycle();
        client.getTablesClient().createTable(scenario.table());

        List<String> names = client.getTablesClient().listTables().tables().stream().map(TableInfo::name).toList();
        assertThat(names).contains(scenario.table());

        client.getTablesClient().deleteTable(scenario.table());
        names = client.getTablesClient().listTables().tables().stream().map(TableInfo::name).toList();
        assertThat(names).doesNotContain(scenario.table());
    }

    @Test
    void putGetScenario() {
        var scenario = fixture.scenarios().putGet();
        createTable(scenario.table());

        client.getKVClient().put(bytes(scenario.table()), bytes(scenario.key()), bytes(scenario.value()));
        var response = client.getKVClient().get(bytes(scenario.table()), bytes(scenario.key()));

        assertThat(response.count()).isEqualTo(1);
        assertThat(response.kvs()).hasSize(1);
        assertThat(response.kvs().get(0).value().toString()).isEqualTo(scenario.value());
    }

    @Test
    void iteratePrefixScenario() {
        var scenario = fixture.scenarios().iteratePrefix();
        createTable(scenario.table());
        seedTable(scenario.table(), scenario.seed());

        List<String> keys = client.getKVClient()
                .iterate(bytes(scenario.table()), bytes(scenario.prefix()), GetOption.builder().isPrefix(true).build())
                .flatMap(response -> response.kvs().stream())
                .map(kv -> kv.key().toString())
                .sorted()
                .toList();

        assertThat(keys).containsExactlyElementsOf(scenario.expectedKeys().stream().sorted().toList());
    }

    @Test
    void revisionFiltersScenario() {
        var scenario = fixture.scenarios().revisionFilters();
        createTable(scenario.table());
        // The watermark is the revision of the last seed write: every seeded key was modified at or before it.
        long watermark = 0;
        for (BlackboxSeedKV kv : scenario.seed()) {
            watermark = client.getKVClient().put(bytes(scenario.table()), bytes(kv.key()), bytes(kv.value())).header().getRevision();
        }
        assertThat(watermark).isPositive();
        seedTable(scenario.table(), scenario.changes());

        var expected = scenario.expected();
        assertThat(prefixKeys(scenario, GetOption.builder().isPrefix(true).withMinModRevision(watermark + 1).build()))
                .containsExactlyElementsOf(expected.minModRevisionAfterSeed());
        assertThat(prefixKeys(scenario, GetOption.builder().isPrefix(true).withMaxModRevision(watermark).build()))
                .containsExactlyElementsOf(expected.maxModRevisionAtSeed());
        assertThat(prefixKeys(scenario, GetOption.builder().isPrefix(true).withMinCreateRevision(watermark + 1).build()))
                .containsExactlyElementsOf(expected.minCreateRevisionAfterSeed());
        assertThat(prefixKeys(scenario, GetOption.builder().isPrefix(true).withMaxCreateRevision(watermark).build()))
                .containsExactlyElementsOf(expected.maxCreateRevisionAtSeed());

        List<String> iterated = client.getKVClient()
                .iterate(bytes(scenario.table()), bytes(scenario.prefix()), GetOption.builder().isPrefix(true).withMinModRevision(watermark + 1).build())
                .flatMap(response -> response.kvs().stream())
                .map(kv -> kv.key().toString())
                .toList();
        assertThat(iterated).containsExactlyElementsOf(expected.minModRevisionAfterSeed());
    }

    @Test
    void txnRevisionFiltersScenario() {
        // A transaction Get carries the same revision filters as a plain Get.
        var scenario = fixture.scenarios().txnRevisionFilters();
        createTable(scenario.table());
        long watermark = 0;
        for (BlackboxSeedKV kv : scenario.seed()) {
            watermark = client.getKVClient().put(bytes(scenario.table()), bytes(kv.key()), bytes(kv.value())).header().getRevision();
        }
        assertThat(watermark).isPositive();
        seedTable(scenario.table(), scenario.changes());

        var expected = scenario.expected();
        assertThat(txnPrefixKeys(scenario, GetOption.builder().isPrefix(true).withMinModRevision(watermark + 1).build()))
                .containsExactlyElementsOf(expected.minModRevisionAfterSeed());
        assertThat(txnPrefixKeys(scenario, GetOption.builder().isPrefix(true).withMaxModRevision(watermark).build()))
                .containsExactlyElementsOf(expected.maxModRevisionAtSeed());
        assertThat(txnPrefixKeys(scenario, GetOption.builder().isPrefix(true).withMinCreateRevision(watermark + 1).build()))
                .containsExactlyElementsOf(expected.minCreateRevisionAfterSeed());
        assertThat(txnPrefixKeys(scenario, GetOption.builder().isPrefix(true).withMaxCreateRevision(watermark).build()))
                .containsExactlyElementsOf(expected.maxCreateRevisionAtSeed());
    }

    private List<String> txnPrefixKeys(BlackboxRevisionFilters scenario, GetOption option) {
        TxnResponse response = client.getKVClient().txn(bytes(scenario.table()))
                .Then(Op.get(bytes(scenario.prefix()), option))
                .commit();
        assertThat(response.responses()).hasSize(1);
        return response.responses().get(0).getResponseRange().getKvsList().stream()
                .map(kv -> kv.getKey().toStringUtf8())
                .toList();
    }

    private List<String> prefixKeys(BlackboxRevisionFilters scenario, GetOption option) {
        return client.getKVClient()
                .get(bytes(scenario.table()), bytes(scenario.prefix()), option)
                .kvs().stream()
                .map(kv -> kv.key().toString())
                .toList();
    }

    @Test
    void deletePrefixScenario() {
        var scenario = fixture.scenarios().deletePrefix();
        createTable(scenario.table());
        seedTable(scenario.table(), scenario.seed());

        var response = client.getKVClient().delete(
                bytes(scenario.table()),
                bytes(scenario.prefix()),
                io.armadakv.core.options.DeleteOption.builder().isPrefix(true).withCount(true).build()
        );

        assertThat(response.deleted()).isEqualTo(scenario.expectedDeleted());

        List<String> keys = client.getKVClient()
                .get(bytes(scenario.table()), ByteSequence.EMPTY, GetOption.builder().withRange(ByteSequence.from(new byte[]{0})).build())
                .kvs().stream()
                .map(kv -> kv.key().toString())
                .sorted()
                .toList();

        assertThat(keys).containsExactlyElementsOf(scenario.remainingKeys().stream().sorted().toList());
    }

    @Test
    void txnSuccessScenario() {
        runTxnScenario(fixture.scenarios().txnSuccess());
    }

    @Test
    void txnFailureScenario() {
        runTxnScenario(fixture.scenarios().txnFailure());
    }

    @Test
    void txnInsertIfAbsentScenario() {
        var scenario = fixture.scenarios().txnInsertIfAbsent();
        createTable(scenario.table());
        // Transactions are not retried, so wait until the freshly created table serves requests.
        assertThat(waitForTableRead(scenario.table(), scenario.key()).kvs()).isEmpty();

        Cmp absent = new Cmp(bytes(scenario.key()), Cmp.Op.EQUAL, CmpTarget.createRevision(0));
        assertThat(txnHolds(scenario.table(), absent, put(scenario.key(), scenario.value()))).isTrue();
        assertThat(txnHolds(scenario.table(), absent, put(scenario.key(), scenario.secondValue()))).isFalse();
        assertValue(scenario.table(), scenario.key(), scenario.value());
    }

    @Test
    void txnCompareAndSwapScenario() {
        var scenario = fixture.scenarios().txnCompareAndSwap();
        createTable(scenario.table());
        client.getKVClient().put(bytes(scenario.table()), bytes(scenario.key()), bytes(scenario.seedValue()));
        var read = client.getKVClient().get(bytes(scenario.table()), bytes(scenario.key()));
        assertThat(read.kvs()).hasSize(1);
        long revision = read.kvs().get(0).modRevision();
        assertThat(revision).isPositive();

        Cmp unchanged = new Cmp(bytes(scenario.key()), Cmp.Op.EQUAL, CmpTarget.modRevision(revision));
        assertThat(txnHolds(scenario.table(), unchanged, put(scenario.key(), scenario.swapValue()))).isTrue();
        assertThat(txnHolds(scenario.table(), unchanged, put(scenario.key(), scenario.staleValue()))).isFalse();
        assertValue(scenario.table(), scenario.key(), scenario.swapValue());
    }

    @Test
    void txnCreateRevisionExistsScenario() {
        var scenario = fixture.scenarios().txnCreateRevisionExists();
        createTable(scenario.table());
        seedTable(scenario.table(), scenario.seed());

        assertThat(txnHolds(scenario.table(), new Cmp(bytes(scenario.presentKey()), Cmp.Op.GREATER, CmpTarget.createRevision(0)))).isTrue();
        assertThat(txnHolds(scenario.table(), new Cmp(bytes(scenario.missingKey()), Cmp.Op.GREATER, CmpTarget.createRevision(0)))).isFalse();
    }

    @Test
    void txnRangeRevisionScenario() {
        var scenario = fixture.scenarios().txnRangeRevision();
        createTable(scenario.table());
        seedTable(scenario.table(), scenario.seed());

        long watermark = client.getKVClient()
                .get(bytes(scenario.table()), bytes(scenario.prefix()), GetOption.builder().isPrefix(true).build())
                .kvs().stream()
                .mapToLong(kv -> kv.modRevision())
                .max()
                .orElseThrow();
        ByteSequence prefix = bytes(scenario.prefix());
        ByteSequence prefixEnd = OptionsUtil.prefixEndOf(prefix);
        ByteSequence missing = bytes(scenario.missingPrefix());
        ByteSequence missingEnd = OptionsUtil.prefixEndOf(missing);

        assertThat(txnHolds(scenario.table(), new Cmp(prefix, prefixEnd, Cmp.Op.LESS, CmpTarget.modRevision(watermark + 1))))
                .as("every key modified at or before the watermark").isTrue();
        assertThat(txnHolds(scenario.table(), new Cmp(prefix, prefixEnd, Cmp.Op.LESS, CmpTarget.modRevision(watermark))))
                .as("a key modified at the watermark").isFalse();
        assertThat(txnHolds(scenario.table(), new Cmp(prefix, prefixEnd, Cmp.Op.GREATER, CmpTarget.createRevision(0))))
                .as("every key exists").isTrue();
        assertThat(txnHolds(scenario.table(), new Cmp(missing, missingEnd, Cmp.Op.EQUAL, CmpTarget.createRevision(0))))
                .as("empty range compares as revision 0").isTrue();
        assertThat(txnHolds(scenario.table(), new Cmp(missing, missingEnd, Cmp.Op.GREATER, CmpTarget.modRevision(0))))
                .as("empty range is not modified").isFalse();
    }

    @Test
    void txnExistsScenario() {
        var scenario = fixture.scenarios().txnExists();
        createTable(scenario.table());
        seedTable(scenario.table(), scenario.seed());

        ByteSequence prefix = bytes(scenario.prefix());
        ByteSequence missing = bytes(scenario.missingPrefix());
        assertThat(txnHolds(scenario.table(), Cmp.exists(bytes(scenario.key())))).as("existing key").isTrue();
        assertThat(txnHolds(scenario.table(), Cmp.exists(bytes(scenario.missingKey())))).as("missing key").isFalse();
        assertThat(txnHolds(scenario.table(), Cmp.exists(prefix, OptionsUtil.prefixEndOf(prefix)))).as("prefix with keys").isTrue();
        assertThat(txnHolds(scenario.table(), Cmp.exists(missing, OptionsUtil.prefixEndOf(missing)))).as("prefix without keys").isFalse();
    }

    private boolean txnHolds(String table, Cmp cmp, Op... thenOps) {
        return client.getKVClient().txn(bytes(table)).If(cmp).Then(thenOps).commit().succeeded();
    }

    private static Op put(String key, String value) {
        return Op.put(bytes(key), bytes(value), io.armadakv.core.options.PutOption.DEFAULT);
    }

    private void assertValue(String table, String key, String value) {
        var get = client.getKVClient().get(bytes(table), bytes(key));
        assertThat(get.kvs()).hasSize(1);
        assertThat(get.kvs().get(0).value().toString()).isEqualTo(value);
    }

    private io.armadakv.core.api.GetResponse waitForTableRead(String table, String key) {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
        while (true) {
            try {
                return client.getKVClient().get(bytes(table), bytes(key));
            } catch (StatusRuntimeException e) {
                if (e.getStatus().getCode() != Status.Code.UNAVAILABLE || System.nanoTime() > deadline) {
                    throw e;
                }
                try {
                    Thread.sleep(200);
                } catch (InterruptedException interruptedException) {
                    Thread.currentThread().interrupt();
                    throw new RuntimeException(interruptedException);
                }
            }
        }
    }

    @Test
    void tablesTokenScenario() throws Exception {
        var scenario = fixture.scenarios().tablesToken();
        String api = "https://0.0.0.0:" + Armada.ARMADA_CLIENT_PORT;
        try (var network = Network.newNetwork();
             var tls = new ArmadaContainer(image, "armada-1", List.of("armada-1"))
                .withNetwork(network)
                .withClusterName("tables-token")
                .withShouldMountDataDirectory(false)
                .withAdditionalArgs(List.of(
                        "--api.address=" + api,
                        "--api.advertise-address=" + api,
                        "--api.cert-filename=/etc/armada/tls/server.pem",
                        "--api.key-filename=/etc/armada/tls/server.key",
                        "--tables.token=" + scenario.token()))
                .withCopyToContainer(Transferable.of(TlsTesting.loadCert("server1.pem").readAllBytes(), 0644), "/etc/armada/tls/server.pem")
                .withCopyToContainer(Transferable.of(TlsTesting.loadCert("server1.key").readAllBytes(), 0644), "/etc/armada/tls/server.key")) {
            tls.start();
            URI endpoint = tls.clientEndpoint();
            String target = "https://" + endpoint.getHost() + ":" + endpoint.getPort();

            try (Client authorized = tlsClient(target, scenario.token());
                 Client anonymous = tlsClient(target, null);
                 Client wrong = tlsClient(target, scenario.token() + "-wrong")) {
                waitUntilReady(authorized);
                whenReady(() -> authorized.getTablesClient().createTable(scenario.table()));
                assertThat(authorized.getTablesClient().listTables().tables().stream().map(TableInfo::name))
                        .contains(scenario.table());

                for (Client unauthorized : List.of(anonymous, wrong)) {
                    assertThat(catchThrowable(() -> unauthorized.getTablesClient().listTables()))
                            .isInstanceOfSatisfying(StatusRuntimeException.class,
                                    e -> assertThat(e.getStatus().getCode()).isEqualTo(Status.Code.UNAUTHENTICATED));
                }

                // The KV API does not check the token.
                anonymous.getKVClient().put(bytes(scenario.table()), bytes("key"), bytes("value"));
            }
        }
    }

    private static Client tlsClient(String target, String token) throws SSLException {
        // The test certificate is not issued for the container host, so skip verification.
        return Client.builder()
                .target(target)
                .negotiationType(NegotiationType.TLS)
                .sslFactory(SSLFactory.builder().withUnsafeTrustMaterial().withUnsafeHostnameVerifier().build())
                .token(token)
                .build();
    }

    @Test
    void memberListScenario() {
        var scenario = fixture.scenarios().memberList();
        var response = client.getClusterClient().memberList();
        assertThat(response.members()).hasSizeGreaterThanOrEqualTo(scenario.minMembers());
    }

    private void runTxnScenario(BlackboxTxnScenario scenario) {
        createTable(scenario.table());
        seedTable(scenario.table(), scenario.seed());

        TxnResponse response = client.getKVClient().txn(bytes(scenario.table()))
                .If(new Cmp(bytes(scenario.compare().key()), Cmp.Op.EQUAL, CmpTarget.value(bytes(scenario.compare().value()))))
                .Then(scenario.successPuts().stream().map(put -> Op.put(bytes(put.key()), bytes(put.value()), io.armadakv.core.options.PutOption.DEFAULT)).toArray(Op[]::new))
                .Else(scenario.failurePuts().stream().map(put -> Op.put(bytes(put.key()), bytes(put.value()), io.armadakv.core.options.PutOption.DEFAULT)).toArray(Op[]::new))
                .commit();

        assertThat(response.succeeded()).isEqualTo(scenario.expectedSucceeded());
        assertThat(response.responses()).hasSize(scenario.expectedResponseCount());

        List<BlackboxSeedKV> expectedPuts = scenario.expectedSucceeded() ? scenario.successPuts() : scenario.failurePuts();
        for (BlackboxSeedKV expected : expectedPuts) {
            var get = client.getKVClient().get(bytes(scenario.table()), bytes(expected.key()));
            assertThat(get.kvs()).hasSize(1);
            assertThat(get.kvs().get(0).value().toString()).isEqualTo(expected.value());
        }

        if (!scenario.expectedSucceeded() && !scenario.successPuts().isEmpty()) {
            var preserved = client.getKVClient().get(bytes(scenario.table()), bytes(scenario.successPuts().get(0).key()));
            assertThat(preserved.kvs()).hasSize(1);
            assertThat(preserved.kvs().get(0).value().toString()).isEqualTo(scenario.seed().get(0).value());
        }
    }

    @Test
    void watchScenario() {
        var scenario = fixture.scenarios().watch();
        createTable(scenario.table());

        long first = apply(scenario.table(), scenario.history().get(0));
        for (var change : scenario.history().subList(1, scenario.history().size())) {
            apply(scenario.table(), change);
        }

        var want = new ArrayList<>(scenario.expectedHistory());
        want.add(scenario.expectedLive());
        var events = new ArrayList<WatchEvent>();
        var option = WatchOption.builder().isPrefix(true).withStartRevision(first).withPrevKV().build();
        try (var watcher = client.getWatchClient().watch(bytes(scenario.table()), bytes(scenario.prefix()), option)) {
            long lastRev = 0;
            while (events.size() < want.size()) {
                var response = watcher.next();
                for (var event : response.events()) {
                    assertThat(event.kv().modRevision()).isGreaterThanOrEqualTo(lastRev);
                    lastRev = event.kv().modRevision();
                    events.add(event);
                }
                if (events.size() == scenario.expectedHistory().size() && !response.events().isEmpty()) {
                    apply(scenario.table(), scenario.live());
                }
            }
        }

        assertThat(events).hasSize(want.size());
        for (int i = 0; i < want.size(); i++) {
            var ev = events.get(i);
            var w = want.get(i);
            assertThat(ev.type().name()).isEqualTo(w.type());
            assertThat(ev.kv().key().toString()).isEqualTo(w.key());
            assertThat(ev.kv().value().toString()).isEqualTo(w.value() == null ? "" : w.value());
            if (w.create()) {
                assertThat(ev.kv().createRevision()).isEqualTo(ev.kv().modRevision());
            }
        }
        var live = events.get(events.size() - 1);
        assertThat(live.prevKv()).isNotNull();
        assertThat(live.prevKv().value().toString()).isEqualTo(scenario.expectedLive().prevValue());

        try (var watcher = client.getWatchClient().watch(bytes(scenario.missingTable()), bytes(scenario.prefix()), WatchOption.builder().isPrefix(true).build())) {
            var thrown = catchThrowable(watcher::hasNext);
            assertThat(thrown).isInstanceOf(WatchException.class).isNotInstanceOf(CompactedException.class);
        }
    }

    private long apply(String table, BlackboxWatchChange change) {
        if (change.delete()) {
            return client.getKVClient().delete(bytes(table), bytes(change.key())).header().getRevision();
        }
        return client.getKVClient().put(bytes(table), bytes(change.key()), bytes(change.value())).header().getRevision();
    }

    private void createTable(String table) {
        client.getTablesClient().createTable(table);
    }

    private static void waitUntilReady(Client client) {
        whenReady(() -> client.getTablesClient().listTables());
    }

    /**
     * Run the call until the server stops rejecting it as not ready.
     */
    private static void whenReady(Runnable call) {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(30);
        while (true) {
            try {
                call.run();
                return;
            } catch (StatusRuntimeException e) {
                if (e.getStatus().getCode() != Status.Code.FAILED_PRECONDITION || System.nanoTime() > deadline) {
                    throw e;
                }
                try {
                    Thread.sleep(500);
                } catch (InterruptedException interruptedException) {
                    Thread.currentThread().interrupt();
                    throw new RuntimeException(interruptedException);
                }
            }
        }
    }

    private void seedTable(String table, List<BlackboxSeedKV> seed) {
        for (BlackboxSeedKV kv : seed) {
            client.getKVClient().put(bytes(table), bytes(kv.key()), bytes(kv.value()));
        }
    }

    private static ByteSequence bytes(String value) {
        return ByteSequence.fromUtf8String(value);
    }

    record BlackboxFixture(String version, String scope, String image, BlackboxScenarios scenarios) {
        static BlackboxFixture load() throws IOException {
            try (InputStream input = CoreBlackboxConformanceTest.class.getClassLoader().getResourceAsStream("blackbox-core.json")) {
                if (input == null) {
                    throw new IOException("missing blackbox-core.json fixture");
                }
                return JsonMapper.builder().build().readValue(input, BlackboxFixture.class);
            }
        }
    }

    record BlackboxScenarios(
            BlackboxTableLifecycle tableLifecycle,
            BlackboxPutGet putGet,
            BlackboxIteratePrefix iteratePrefix,
            BlackboxRevisionFilters revisionFilters,
            BlackboxRevisionFilters txnRevisionFilters,
            BlackboxDeletePrefix deletePrefix,
            BlackboxTxnScenario txnSuccess,
            BlackboxTxnScenario txnFailure,
            BlackboxTxnInsertIfAbsent txnInsertIfAbsent,
            BlackboxTxnCompareAndSwap txnCompareAndSwap,
            BlackboxTxnCreateRevisionExists txnCreateRevisionExists,
            BlackboxTxnRangeRevision txnRangeRevision,
            BlackboxTxnExists txnExists,
            BlackboxWatch watch,
            BlackboxMemberList memberList,
            BlackboxTablesToken tablesToken
    ) {
    }

    record BlackboxTablesToken(String token, String table) {
    }

    record BlackboxWatch(String table, String missingTable, String prefix, List<BlackboxWatchChange> history,
                         List<BlackboxWatchEvent> expectedHistory, BlackboxWatchChange live, BlackboxWatchEvent expectedLive) {
    }

    record BlackboxWatchChange(String key, String value, boolean delete) {
    }

    record BlackboxWatchEvent(String type, String key, String value, boolean create, String prevValue) {
    }

    record BlackboxTableLifecycle(String table) {
    }

    record BlackboxPutGet(String table, String key, String value) {
    }

    record BlackboxSeedKV(String key, String value) {
    }

    record BlackboxIteratePrefix(String table, List<BlackboxSeedKV> seed, String prefix, List<String> expectedKeys) {
    }

    record BlackboxRevisionFilters(String table, List<BlackboxSeedKV> seed, List<BlackboxSeedKV> changes, String prefix,
                                   BlackboxRevisionFiltersExpected expected) {
    }

    record BlackboxRevisionFiltersExpected(List<String> minModRevisionAfterSeed, List<String> maxModRevisionAtSeed,
                                           List<String> minCreateRevisionAfterSeed, List<String> maxCreateRevisionAtSeed) {
    }

    record BlackboxDeletePrefix(String table, List<BlackboxSeedKV> seed, String prefix, long expectedDeleted,
                                List<String> remainingKeys) {
    }

    record BlackboxTxnCompare(String key, String value) {
    }

    record BlackboxTxnScenario(
            String table,
            List<BlackboxSeedKV> seed,
            BlackboxTxnCompare compare,
            List<BlackboxSeedKV> successPuts,
            List<BlackboxSeedKV> failurePuts,
            boolean expectedSucceeded,
            int expectedResponseCount
    ) {
    }

    record BlackboxTxnInsertIfAbsent(String table, String key, String value, String secondValue) {
    }

    record BlackboxTxnCompareAndSwap(String table, String key, String seedValue, String swapValue, String staleValue) {
    }

    record BlackboxTxnCreateRevisionExists(String table, List<BlackboxSeedKV> seed, String presentKey, String missingKey) {
    }

    record BlackboxTxnRangeRevision(String table, List<BlackboxSeedKV> seed, String prefix, String missingPrefix) {
    }

    record BlackboxTxnExists(String table, List<BlackboxSeedKV> seed, String key, String missingKey, String prefix,
                             String missingPrefix) {
    }

    record BlackboxMemberList(int minMembers) {
    }
}
