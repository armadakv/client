/*
 * Copyright Armada Contributors
 */

package io.armadakv.core;

import armada.v1.ListTablesRequest;
import armada.v1.ListTablesResponse;
import armada.v1.TablesGrpc;
import io.grpc.Server;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.netty.shaded.io.grpc.netty.NegotiationType;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.StreamObserver;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.time.Duration;
import java.time.temporal.ChronoUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.catchThrowable;

class ClientBuilderRetryTest {

    private Server server;

    @AfterEach
    void tearDown() throws InterruptedException {
        if (server != null) {
            server.shutdownNow().awaitTermination();
        }
    }

    @Test
    void acceptsDefaultConfigs() {
        new ClientBuilder().retry(RetryConfig.DEFAULT);
        new ClientBuilder().retry(RetryConfig.NO_RETRY);
        new ClientBuilder().retry(new RetryConfig(3, 10, 100, ChronoUnit.MILLIS, Duration.ofSeconds(5)));
    }

    @Test
    void appliesRetryConfig() throws Exception {
        var calls = new AtomicInteger();
        server = NettyServerBuilder.forAddress(new InetSocketAddress("127.0.0.1", 0))
                .addService(new TablesGrpc.TablesImplBase() {
                    @Override
                    public void list(ListTablesRequest request, StreamObserver<ListTablesResponse> responseObserver) {
                        calls.incrementAndGet();
                        responseObserver.onError(Status.UNAVAILABLE.withDescription("try again").asRuntimeException());
                    }
                })
                .build()
                .start();

        try (var client = Client.builder()
                .target("http://127.0.0.1:" + server.getPort())
                .negotiationType(NegotiationType.PLAINTEXT)
                .retry(new RetryConfig(2, 1, 5, ChronoUnit.MILLIS, null))
                .build()) {
            var thrown = catchThrowable(() -> client.getTablesClient().listTables());

            assertThat(thrown).isInstanceOf(StatusRuntimeException.class);
            assertThat(((StatusRuntimeException) thrown).getStatus().getCode()).isEqualTo(Status.Code.UNAVAILABLE);
        }
        // The first attempt plus maxAttempts retries.
        assertThat(calls).hasValue(3);
    }

    @Test
    void rejectsNullConfig() {
        assertThatThrownBy(() -> new ClientBuilder().retry(null))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("retryConfig can't be null");
    }

    @Test
    void rejectsNullUnit() {
        assertThatThrownBy(() -> new ClientBuilder().retry(new RetryConfig(1, 10, 100, null, null)))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("unit can't be null");
    }

    @Test
    void rejectsNegativeMaxAttempts() {
        assertThatThrownBy(() -> new ClientBuilder().retry(new RetryConfig(-1, 10, 100, ChronoUnit.MILLIS, null)))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("maxAttempts must be greater than or equal to 0, got -1");
    }

    @Test
    void rejectsNonPositiveDelay() {
        assertThatThrownBy(() -> new ClientBuilder().retry(new RetryConfig(1, 0, 100, ChronoUnit.MILLIS, null)))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("delay must be greater than 0, got 0");
        assertThatThrownBy(() -> new ClientBuilder().retry(new RetryConfig(1, -5, 100, ChronoUnit.MILLIS, null)))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("delay must be greater than 0, got -5");
    }

    @Test
    void rejectsMaxDelayNotGreaterThanDelay() {
        assertThatThrownBy(() -> new ClientBuilder().retry(new RetryConfig(1, 100, 50, ChronoUnit.MILLIS, null)))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("maxDelay must be greater than delay, got maxDelay 50 and delay 100");
        assertThatThrownBy(() -> new ClientBuilder().retry(new RetryConfig(1, 100, 100, ChronoUnit.MILLIS, null)))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("maxDelay must be greater than delay, got maxDelay 100 and delay 100");
    }

    @Test
    void rejectsMaxDurationNotGreaterThanDelay() {
        assertThatThrownBy(() -> new ClientBuilder().retry(new RetryConfig(1, 100, 1000, ChronoUnit.MILLIS, Duration.ofMillis(100))))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessage("maxDuration must be greater than delay, got maxDuration PT0.1S and delay PT0.1S");
    }
}
