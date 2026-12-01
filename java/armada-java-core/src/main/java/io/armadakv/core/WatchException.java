/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core;

/**
 * Thrown when the server cancels or rejects a watch.
 */
public class WatchException extends RuntimeException {

    private final String cancelReason;

    public WatchException(String cancelReason) {
        super("watch canceled: " + cancelReason);
        this.cancelReason = cancelReason;
    }

    /**
     * The reason given by the server.
     *
     * @return the cancel reason.
     */
    public String getCancelReason() {
        return cancelReason;
    }
}
