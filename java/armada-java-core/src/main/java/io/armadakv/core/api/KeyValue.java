/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.api;

/**
 * A key-value pair. Revisions are 0 where the server does not report them.
 *
 * @param key            the key
 * @param value          the value
 * @param createRevision the revision that created the current incarnation of the key
 * @param modRevision    the revision of the last modification of the key
 */
public record KeyValue(ByteSequence key, ByteSequence value, long createRevision, long modRevision) {

    public KeyValue(ByteSequence key, ByteSequence value) {
        this(key, value, 0L, 0L);
    }
}
