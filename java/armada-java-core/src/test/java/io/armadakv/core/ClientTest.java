package io.armadakv.core;

import io.grpc.netty.shaded.io.grpc.netty.NegotiationType;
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
}
