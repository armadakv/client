/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core;

import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.WatchResponse;
import io.armadakv.core.options.WatchOption;

import java.util.Iterator;
import java.util.Spliterator;
import java.util.Spliterators;
import java.util.stream.Stream;
import java.util.stream.StreamSupport;

public interface Watch extends CloseableClient {

    /**
     * Watch changes of a key.
     *
     * @param table table in ByteSequence
     * @param key   key in ByteSequence
     * @return Watcher
     */
    Watcher watch(ByteSequence table, ByteSequence key);

    /**
     * Watch changes of a key or a key range. The watch resumes transparently on connection loss.
     *
     * @param table  table in ByteSequence
     * @param key    key in ByteSequence
     * @param option watch options
     * @return Watcher
     */
    Watcher watch(ByteSequence table, ByteSequence key, WatchOption option);

    /**
     * A blocking iterator of watch responses. {@code hasNext()} blocks until a response arrives and returns
     * false once closed. It throws {@link WatchException} or {@link CompactedException} when the server
     * cancels the watch, and {@link io.grpc.StatusRuntimeException} on other failures.
     */
    interface Watcher extends Iterator<WatchResponse>, AutoCloseable {

        /**
         * Cancel the watch. Safe to call from any thread.
         */
        @Override
        void close();

        /**
         * A stream over this watcher that closes it when closed.
         *
         * @return Stream of responses
         */
        default Stream<WatchResponse> stream() {
            return StreamSupport.stream(Spliterators.spliteratorUnknownSize(this, Spliterator.ORDERED | Spliterator.NONNULL), false)
                    .onClose(this::close);
        }
    }
}
