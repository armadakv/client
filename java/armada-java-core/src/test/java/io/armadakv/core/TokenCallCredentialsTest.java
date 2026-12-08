/*
 * Copyright Armada Contributors
 */

package io.armadakv.core;

import armada.v1.ListTablesRequest;
import armada.v1.ListTablesResponse;
import armada.v1.TablesGrpc;
import io.grpc.Attributes;
import io.grpc.CallCredentials;
import io.grpc.CallOptions;
import io.grpc.Channel;
import io.grpc.ClientCall;
import io.grpc.ClientInterceptor;
import io.grpc.ClientInterceptors;
import io.grpc.ManagedChannel;
import io.grpc.Metadata;
import io.grpc.MethodDescriptor;
import io.grpc.SecurityLevel;
import io.grpc.Server;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.ServerInterceptors;
import io.grpc.Status;
import io.grpc.inprocess.InProcessChannelBuilder;
import io.grpc.inprocess.InProcessServerBuilder;
import io.grpc.netty.shaded.io.grpc.netty.GrpcSslContexts;
import io.grpc.netty.shaded.io.grpc.netty.NegotiationType;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.StreamObserver;
import io.grpc.testing.TlsTesting;
import nl.altindag.ssl.SSLFactory;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class TokenCallCredentialsTest {

    private final List<Metadata> headers = new CopyOnWriteArrayList<>();
    private final List<AutoCloseable> resources = new ArrayList<>();

    @AfterEach
    void tearDown() throws Exception {
        for (AutoCloseable resource : resources) {
            resource.close();
        }
    }

    @Test
    void sendsBearerToken() throws Exception {
        String name = UUID.randomUUID().toString();
        Server server = InProcessServerBuilder.forName(name).directExecutor().addService(recordingTables()).build().start();
        ManagedChannel channel = InProcessChannelBuilder.forName(name).directExecutor().build();
        resources.add(() -> shutdown(channel, server));

        var stub = TablesGrpc.newBlockingStub(ClientInterceptors.intercept(channel, new TokenCallCredentials("secret").interceptor()));
        stub.list(ListTablesRequest.getDefaultInstance());

        assertThat(headers).hasSize(1);
        assertThat(headers.get(0).get(TokenCallCredentials.AUTHORIZATION)).isEqualTo("Bearer secret");
    }

    @Test
    void refusesInsecureTransport() {
        var failure = new AtomicReference<Status>();
        var applied = new AtomicReference<Metadata>();
        new TokenCallCredentials("secret").applyRequestMetadata(requestInfo(SecurityLevel.NONE), Runnable::run,
                new CallCredentials.MetadataApplier() {
                    @Override
                    public void apply(Metadata headers) {
                        applied.set(headers);
                    }

                    @Override
                    public void fail(Status status) {
                        failure.set(status);
                    }
                });

        assertThat(applied.get()).isNull();
        assertThat(failure.get().getCode()).isEqualTo(Status.Code.UNAUTHENTICATED);
    }

    @Test
    void buildRejectsPlaintextWithToken() {
        assertThatThrownBy(() -> Client.builder()
                .target("ip://127.0.0.1:8443")
                .negotiationType(NegotiationType.PLAINTEXT)
                .token("secret")
                .build())
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("insecure connection");
    }

    @Test
    void buildRejectsHttpTargetWithToken() {
        // An http:// target negotiates plaintext unless TLS is set explicitly.
        assertThatThrownBy(() -> Client.builder()
                .target("http://127.0.0.1:8443")
                .token("secret")
                .build())
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("insecure connection");
    }

    @Test
    void clientSendsTokenOverTls() throws Exception {
        assertThat(headersOverTls("secret").get(TokenCallCredentials.AUTHORIZATION)).isEqualTo("Bearer secret");
    }

    @Test
    void clientWithoutTokenSendsNoAuthorization() throws Exception {
        assertThat(headersOverTls(null).get(TokenCallCredentials.AUTHORIZATION)).isNull();
    }

    @Test
    void tokenComposesWithCredentialsSetByCallerInterceptor() throws Exception {
        Metadata.Key<String> callerKey = Metadata.Key.of("x-caller", Metadata.ASCII_STRING_MARSHALLER);
        CallCredentials callerCredentials = new CallCredentials() {
            @Override
            public void applyRequestMetadata(RequestInfo requestInfo, java.util.concurrent.Executor appExecutor, MetadataApplier applier) {
                Metadata metadata = new Metadata();
                metadata.put(callerKey, "yes");
                applier.apply(metadata);
            }
        };
        ClientInterceptor callerInterceptor = new ClientInterceptor() {
            @Override
            public <ReqT, RespT> ClientCall<ReqT, RespT> interceptCall(MethodDescriptor<ReqT, RespT> method, CallOptions callOptions, Channel next) {
                return next.newCall(method, callOptions.withCallCredentials(callerCredentials));
            }
        };
        Metadata received = headersOverTls("secret", callerInterceptor);
        assertThat(received.get(TokenCallCredentials.AUTHORIZATION)).isEqualTo("Bearer secret");
        assertThat(received.get(callerKey)).isEqualTo("yes");
    }

    private Metadata headersOverTls(String token, ClientInterceptor... interceptors) throws Exception {
        Server server = NettyServerBuilder.forAddress(new InetSocketAddress("127.0.0.1", 0))
                .sslContext(GrpcSslContexts.forServer(TlsTesting.loadCert("server1.pem"), TlsTesting.loadCert("server1.key")).build())
                .addService(recordingTables())
                .build()
                .start();
        resources.add(() -> server.shutdownNow().awaitTermination(10, TimeUnit.SECONDS));

        // The test certificate is not issued for 127.0.0.1, so skip verification.
        SSLFactory sslFactory = SSLFactory.builder().withUnsafeTrustMaterial().withUnsafeHostnameVerifier().build();
        ClientBuilder builder = Client.builder()
                .target("https://127.0.0.1:" + server.getPort())
                .negotiationType(NegotiationType.TLS)
                .sslFactory(sslFactory)
                .token(token);
        if (interceptors.length > 0) {
            builder.interceptor(interceptors[0], java.util.Arrays.copyOfRange(interceptors, 1, interceptors.length));
        }
        try (Client client = builder.build()) {
            client.getTablesClient().listTables();
        }
        assertThat(headers).hasSize(1);
        return headers.get(0);
    }

    private io.grpc.ServerServiceDefinition recordingTables() {
        ServerInterceptor recorder = new ServerInterceptor() {
            @Override
            public <ReqT, RespT> ServerCall.Listener<ReqT> interceptCall(ServerCall<ReqT, RespT> call, Metadata metadata, ServerCallHandler<ReqT, RespT> next) {
                headers.add(metadata);
                return next.startCall(call, metadata);
            }
        };
        return ServerInterceptors.intercept(new TablesGrpc.TablesImplBase() {
            @Override
            public void list(ListTablesRequest request, StreamObserver<ListTablesResponse> responseObserver) {
                responseObserver.onNext(ListTablesResponse.getDefaultInstance());
                responseObserver.onCompleted();
            }
        }, recorder);
    }

    private static CallCredentials.RequestInfo requestInfo(SecurityLevel level) {
        return new CallCredentials.RequestInfo() {
            @Override
            public MethodDescriptor<?, ?> getMethodDescriptor() {
                return TablesGrpc.getListMethod();
            }

            @Override
            public SecurityLevel getSecurityLevel() {
                return level;
            }

            @Override
            public String getAuthority() {
                return "localhost";
            }

            @Override
            public Attributes getTransportAttrs() {
                return Attributes.EMPTY;
            }
        };
    }

    private static void shutdown(ManagedChannel channel, Server server) throws InterruptedException {
        channel.shutdownNow().awaitTermination(10, TimeUnit.SECONDS);
        server.shutdownNow().awaitTermination(10, TimeUnit.SECONDS);
    }
}
