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

import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

public class WatchImpl extends Impl implements Watch {

    private static final ByteString ALL_KEYS = ByteString.copyFrom(new byte[]{0});

    private final WatchGrpc.WatchStub stub;
    private final RetryConfig retryConfig;
    private final Set<WatcherImpl> watchers = ConcurrentHashMap.newKeySet();
    private volatile boolean closed;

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
        if (closed) {
            throw new IllegalStateException("watch client is closed");
        }
        var watcher = new WatcherImpl(stub, createRequest(table, key, option), option.getStartRevision(), retryConfig, watchers::remove);
        watchers.add(watcher);
        // A close racing with this call may have missed the new watcher.
        if (closed) {
            watcher.close();
        }
        return watcher;
    }

    /**
     * Closes every open watcher and rejects new watches.
     */
    @Override
    public void close() {
        closed = true;
        watchers.forEach(WatcherImpl::close);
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
