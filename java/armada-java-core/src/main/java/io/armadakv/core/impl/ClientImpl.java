/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import io.armadakv.core.*;
import io.grpc.ManagedChannel;

public final class ClientImpl implements Client {

    private final KV kvClient;
    private final Cluster clusterClient;
    private final Tables tables;
    private final Watch watchClient;
    private final ManagedChannel channel;

    public ClientImpl(ManagedChannel channel, RetryConfig retryConfig) {
        this.channel = channel;
        this.kvClient = new KVImpl(channel, retryConfig);
        this.clusterClient = new ClusterImpl(channel, retryConfig);
        this.tables = new TablesImpl(channel, retryConfig);
        this.watchClient = new WatchImpl(channel, retryConfig);
    }

    @Override
    public KV getKVClient() {
        return kvClient;
    }

    @Override
    public Cluster getClusterClient() {
        return clusterClient;
    }

    @Override
    public Tables getTablesClient() {
        return tables;
    }

    @Override
    public Watch getWatchClient() {
        return watchClient;
    }

    @Override
    public void close() throws Exception {
        watchClient.close();
        channel.shutdown();
    }
}
