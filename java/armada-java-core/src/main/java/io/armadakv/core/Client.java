/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core;

public interface Client extends AutoCloseable {

    static ClientBuilder builder() {
        return new ClientBuilder();
    }

	KV getKVClient();

	Cluster getClusterClient();

	Tables getTablesClient();

	/**
	 * Returns the watch client. Throws {@link UnsupportedOperationException} unless overridden.
	 *
	 * @return the watch client.
	 */
	default Watch getWatchClient() {
		throw new UnsupportedOperationException("watch is not supported by " + getClass().getName());
	}
}
