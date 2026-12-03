/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.api;

/**
 * A single change of one key.
 *
 * @param type   the kind of change
 * @param kv     the key-value pair after the change; for a DELETE only the key and revisions
 * @param prevKv the key-value pair before the change, or {@code null} if not requested or unavailable
 */
public record WatchEvent(EventType type, KeyValue kv, KeyValue prevKv) {

    public enum EventType {
        PUT,
        DELETE
    }
}
