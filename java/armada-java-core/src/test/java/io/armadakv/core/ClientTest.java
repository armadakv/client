package io.armadakv.core;

import armada.v1.KVGrpc;
import armada.v1.RangeRequest;
import armada.v1.RangeResponse;
import armada.v1.ResponseHeader;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.encoding.SnappyCodec;
import io.grpc.CompressorRegistry;
import io.grpc.DecompressorRegistry;
import io.grpc.Server;
import io.grpc.netty.shaded.io.grpc.netty.NegotiationType;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.StreamObserver;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class ClientTest {
    @Test
    void targetCannotBeBlank() {
        assertThatThrownBy(() -> new ClientBuilder().target(""))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @ParameterizedTest
    @CsvSource({
            "http://127.0.0.1:8443, PLAINTEXT",
            "HTTP://127.0.0.1:8443, PLAINTEXT",
            "https://127.0.0.1:8443, TLS",
            "'ip://127.0.0.1:8443,127.0.0.2:8443', TLS",
            "127.0.0.1:8443, TLS",
            "dns:///armada:8443, TLS",
    })
    void negotiationTypeFollowsTargetScheme(String target, NegotiationType expected) {
        assertThat(ClientBuilder.resolveNegotiationType(target, null)).isEqualTo(expected);
    }

    @ParameterizedTest
    @CsvSource({
            "http://127.0.0.1:8443, TLS",
            "https://127.0.0.1:8443, PLAINTEXT",
            "ip://127.0.0.1:8443, PLAINTEXT",
    })
    void explicitNegotiationTypeWins(String target, NegotiationType explicit) {
        assertThat(ClientBuilder.resolveNegotiationType(target, explicit)).isEqualTo(explicit);
    }

    @ParameterizedTest
    @CsvSource({"http", "HTTP", "Http"})
    void httpTargetConnectsInPlaintextWhateverTheSchemeCase(String scheme) throws Exception {
        // The client compresses requests with snappy.
        CompressorRegistry compressors = CompressorRegistry.getDefaultInstance();
        compressors.register(SnappyCodec.INSTANCE);
        Server server = NettyServerBuilder.forPort(0)
                .decompressorRegistry(DecompressorRegistry.getDefaultInstance().with(SnappyCodec.INSTANCE, true))
                .compressorRegistry(compressors)
                .addService(new KVGrpc.KVImplBase() {
                    @Override
                    public void range(RangeRequest request, StreamObserver<RangeResponse> responseObserver) {
                        responseObserver.onNext(RangeResponse.newBuilder()
                                .setHeader(ResponseHeader.newBuilder().setRevision(7))
                                .build());
                        responseObserver.onCompleted();
                    }
                })
                .build()
                .start();
        try (Client client = Client.builder().target(scheme + "://127.0.0.1:" + server.getPort()).build()) {
            var response = client.getKVClient().get(ByteSequence.fromUtf8String("table"), ByteSequence.fromUtf8String("key"));
            assertThat(response.header().getRevision()).isEqualTo(7);
        } finally {
            server.shutdownNow().awaitTermination();
        }
    }

    @ParameterizedTest
    @CsvSource({
        "HTTP://host:8443, http://host:8443",
        "Https://host:8443, https://host:8443",
        "host:8443, host:8443",
        "dns:///Host:8443, dns:///Host:8443",
    })
    void schemeIsLowerCased(String target, String expected) {
        assertThat(ClientBuilder.normalizeScheme(target)).isEqualTo(expected);
    }
}
