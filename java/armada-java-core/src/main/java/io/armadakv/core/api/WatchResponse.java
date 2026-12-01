/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.api;

import java.util.List;

/**
 * Events of one or more complete revisions, or a progress notification when there are none.
 *
 * @param header the response header
 * @param events the events in revision order
 */
public record WatchResponse(Header header, List<WatchEvent> events) implements Response {

    /**
     * A progress notification: every event up to {@code header().getRevision()} has been delivered.
     *
     * @return true if this response carries no events.
     */
    public boolean isProgressNotify() {
        return events.isEmpty();
    }
}
