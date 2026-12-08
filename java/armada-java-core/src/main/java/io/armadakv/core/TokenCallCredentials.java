/*
 * Copyright Armada Contributors
 */

package io.armadakv.core;

import io.grpc.CallCredentials;
import io.grpc.CallOptions;
import io.grpc.Channel;
import io.grpc.ClientCall;
import io.grpc.ClientInterceptor;
import io.grpc.CompositeCallCredentials;
import io.grpc.Metadata;
import io.grpc.MethodDescriptor;
import io.grpc.SecurityLevel;
import io.grpc.Status;

import java.util.concurrent.Executor;

/**
 * Sends {@code authorization: Bearer <token>} with every call, and only over a secure transport.
 */
final class TokenCallCredentials extends CallCredentials {
    static final Metadata.Key<String> AUTHORIZATION = Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);

    private final String token;

    TokenCallCredentials(String token) {
        this.token = token;
    }

    @Override
    public void applyRequestMetadata(RequestInfo requestInfo, Executor appExecutor, MetadataApplier applier) {
        if (requestInfo.getSecurityLevel() != SecurityLevel.PRIVACY_AND_INTEGRITY) {
            applier.fail(Status.UNAUTHENTICATED.withDescription(
                    "refusing to send the token over an insecure connection; use TLS"));
            return;
        }
        Metadata headers = new Metadata();
        headers.put(AUTHORIZATION, "Bearer " + token);
        applier.apply(headers);
    }

    /**
     * An interceptor adding these credentials to every call, next to any credentials the call already has.
     */
    ClientInterceptor interceptor() {
        return new ClientInterceptor() {
            @Override
            public <ReqT, RespT> ClientCall<ReqT, RespT> interceptCall(MethodDescriptor<ReqT, RespT> method, CallOptions callOptions, Channel next) {
                CallCredentials existing = callOptions.getCredentials();
                CallCredentials credentials = existing == null
                        ? TokenCallCredentials.this
                        : new CompositeCallCredentials(existing, TokenCallCredentials.this);
                return next.newCall(method, callOptions.withCallCredentials(credentials));
            }
        };
    }
}
