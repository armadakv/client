/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import armada.v1.WatchCreateRequest;
import armada.v1.WatchGrpc;
import com.google.protobuf.ByteString;
import io.armadakv.core.RetryConfig;
import io.armadakv.core.Watch;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.options.OptionsUtil;
import io.armadakv.core.options.WatchOption;
import io.grpc.Channel;

public class WatchImpl extends Impl implements Watch {

    private static final ByteString ALL_KEYS = ByteString.copyFrom(new byte[]{0});

    private final WatchGrpc.WatchStub stub;
    private final RetryConfig retryConfig;

    WatchImpl(Channel channel, RetryConfig retryConfig) {
        super(retryConfig);
        this.stub = WatchGrpc.newStub(channel);
        this.retryConfig = retryConfig;
    }

    @Override
    public Watcher watch(ByteSequence table, ByteSequence key) {
        return watch(table, key, WatchOption.DEFAULT);
    }

    @Override
    public Watcher watch(ByteSequence table, ByteSequence key, WatchOption option) {
        return new WatcherImpl(stub, createRequest(table, key, option), option.getStartRevision(), retryConfig);
    }

    static WatchCreateRequest createRequest(ByteSequence table, ByteSequence key, WatchOption option) {
        var builder = WatchCreateRequest.newBuilder()
                .setTable(ByteString.copyFrom(table.getBytes()))
                .setStartRevision(option.getStartRevision())
                .setPrevKv(option.isPrevKV())
                .setProgressNotify(option.isProgressNotify())
                .setFragment(true);
        if (option.isAll()) {
            builder.setRangeEnd(ALL_KEYS);
        } else {
            builder.setKey(ByteString.copyFrom(key.getBytes()))
                    .setRangeEnd(option.getEndKey()
                            .map(byteSequence -> ByteString.copyFrom(byteSequence.getBytes()))
                            .orElseGet(() -> option.isPrefix() ? ByteString.copyFrom(OptionsUtil.prefixEndOf(key).getBytes()) : ByteString.EMPTY));
        }
        if (option.isNoPut()) {
            builder.addFilters(WatchCreateRequest.FilterType.NOPUT);
        }
        if (option.isNoDelete()) {
            builder.addFilters(WatchCreateRequest.FilterType.NODELETE);
        }
        return builder.build();
    }
}
