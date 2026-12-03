/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core;

/**
 * Thrown when the revisions a watch needs are no longer available. Re-read the state and start a new watch.
 */
public class CompactedException extends WatchException {

    private final long compactRevision;

    public CompactedException(String cancelReason, long compactRevision) {
        super(cancelReason);
        this.compactRevision = compactRevision;
    }

    /**
     * The first available revision.
     *
     * @return the compact revision.
     */
    public long getCompactRevision() {
        return compactRevision;
    }
}
