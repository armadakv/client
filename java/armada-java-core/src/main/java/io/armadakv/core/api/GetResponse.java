/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.api;

import java.util.List;

/**
 * The result of a range read.
 *
 * @param header the response header
 * @param kvs    the key-value pairs returned
 * @param count  the number of keys in the requested range
 * @param more   whether more keys exist in the requested range than were returned, for example because of a limit
 */
public record GetResponse(Header header, List<KeyValue> kvs, long count, boolean more) implements Response {

    /**
     * Create a response without the {@code more} flag set.
     *
     * @param header the response header
     * @param kvs    the key-value pairs returned
     * @param count  the number of keys in the requested range
     */
    public GetResponse(Header header, List<KeyValue> kvs, long count) {
        this(header, kvs, count, false);
    }
}
