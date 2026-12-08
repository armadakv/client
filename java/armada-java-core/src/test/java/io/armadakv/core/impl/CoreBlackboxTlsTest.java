/*
 * Copyright Armada Contributors
 */

package io.armadakv.core.impl;

import io.armadakv.core.Client;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.test.Armada;
import io.armadakv.test.ArmadaCertificateAuthority;
import io.armadakv.test.ArmadaCluster;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.netty.shaded.io.grpc.netty.NegotiationType;
import nl.altindag.ssl.SSLFactory;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.DockerClientFactory;

import java.net.URI;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Runs the black-box put/get scenario against an Armada server that serves its API over TLS.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CoreBlackboxTlsTest {

    private CoreBlackboxConformanceTest.BlackboxFixture fixture;
    private ArmadaCluster cluster;
    private Client client;

    @BeforeAll
    void setUp() throws Exception {
        Assumptions.assumeTrue("1".equals(System.getenv("ARMADA_BLACKBOX")), "black-box conformance disabled");
        Assumptions.assumeTrue(DockerClientFactory.instance().isDockerAvailable(), "docker unavailable");

        fixture = CoreBlackboxConformanceTest.BlackboxFixture.load();
        String image = System.getenv("ARMADA_IMAGE");
        if (image == null || image.isBlank()) {
            image = fixture.image() != null && !fixture.image().isBlank() ? fixture.image() : Armada.CONTAINER_IMAGE;
        }

        cluster = Armada.builder()
                .withNodes(1)
                .withMountedDataDirectory(false)
                .withSsl(true)
                .withImage(image)
                .build();
        cluster.start();

        ArmadaCertificateAuthority ca = cluster.certificateAuthority().orElseThrow();
        URI endpoint = cluster.clientEndpoints().get(0);
        assertThat(endpoint.getScheme()).isEqualTo("https");
        client = Client.builder()
                .negotiationType(NegotiationType.TLS)
                .sslFactory(SSLFactory.builder().withTrustMaterial(ca.certificate()).build())
                .target("https://" + endpoint.getHost() + ":" + endpoint.getPort())
                .build();

        waitUntilReady();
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
    void putGetOverTls() {
        var scenario = fixture.scenarios().putGet();
        client.getTablesClient().createTable(scenario.table());

        ByteSequence table = ByteSequence.fromUtf8String(scenario.table());
        client.getKVClient().put(table, ByteSequence.fromUtf8String(scenario.key()), ByteSequence.fromUtf8String(scenario.value()));
        var response = client.getKVClient().get(table, ByteSequence.fromUtf8String(scenario.key()));

        assertThat(response.kvs()).hasSize(1);
        assertThat(response.kvs().get(0).value().toString()).isEqualTo(scenario.value());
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
