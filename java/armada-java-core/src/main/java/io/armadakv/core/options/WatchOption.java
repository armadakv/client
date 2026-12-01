/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.options;

import io.armadakv.core.api.ByteSequence;

import java.util.Optional;

import static com.google.common.base.Preconditions.checkArgument;

/**
 * The options for watch operation.
 */
public final class WatchOption {

    public static final WatchOption DEFAULT = builder().build();

    private final ByteSequence endKey;
    private final boolean prefix;
    private final boolean all;
    private final long startRevision;
    private final boolean prevKV;
    private final boolean noPut;
    private final boolean noDelete;
    private final boolean progressNotify;

    private WatchOption(
            ByteSequence endKey,
            boolean prefix,
            boolean all,
            long startRevision,
            boolean prevKV,
            boolean noPut,
            boolean noDelete,
            boolean progressNotify) {
        this.endKey = endKey;
        this.prefix = prefix;
        this.all = all;
        this.startRevision = startRevision;
        this.prevKV = prevKV;
        this.noPut = noPut;
        this.noDelete = noDelete;
        this.progressNotify = progressNotify;
    }

    public static Builder builder() {
        return new Builder();
    }

    public Optional<ByteSequence> getEndKey() {
        return Optional.ofNullable(endKey);
    }

    public boolean isPrefix() {
        return prefix;
    }

    public boolean isAll() {
        return all;
    }

    /**
     * The revision to watch from, inclusive; 0 means from now.
     *
     * @return the start revision.
     */
    public long getStartRevision() {
        return startRevision;
    }

    public boolean isPrevKV() {
        return prevKV;
    }

    public boolean isNoPut() {
        return noPut;
    }

    public boolean isNoDelete() {
        return noDelete;
    }

    public boolean isProgressNotify() {
        return progressNotify;
    }

    public static final class Builder {

        private ByteSequence endKey;
        private boolean prefix = false;
        private boolean all = false;
        private long startRevision = 0L;
        private boolean prevKV = false;
        private boolean noPut = false;
        private boolean noDelete = false;
        private boolean progressNotify = false;

        private Builder() {
        }

        /**
         * Watch the range [key, endKey). If end key is '\0', all keys {@literal >=} key are watched.
         *
         * @param endKey end key
         * @return builder
         */
        public Builder withRange(ByteSequence endKey) {
            this.endKey = endKey;
            return this;
        }

        /**
         * Watch all keys with the given key as prefix.
         *
         * @param prefix flag to watch the key as a prefix
         * @return builder
         */
        public Builder isPrefix(boolean prefix) {
            this.prefix = prefix;
            return this;
        }

        /**
         * Watch every key of the table; the key argument is ignored.
         *
         * @param all flag to watch the whole table
         * @return builder
         */
        public Builder isAll(boolean all) {
            this.all = all;
            return this;
        }

        /**
         * Replay events from the given revision, inclusive, followed by live events. 0, the default, means from now.
         *
         * @param revision the start revision
         * @return builder
         */
        public Builder withStartRevision(long revision) {
            checkArgument(revision >= 0, "revision must not be negative: revision=%s", revision);
            this.startRevision = revision;
            return this;
        }

        /**
         * Deliver the previous key-value pair with each event.
         *
         * @return builder
         */
        public Builder withPrevKV() {
            this.prevKV = true;
            return this;
        }

        /**
         * Filter out PUT events.
         *
         * @return builder
         */
        public Builder withNoPut() {
            this.noPut = true;
            return this;
        }

        /**
         * Filter out DELETE events.
         *
         * @return builder
         */
        public Builder withNoDelete() {
            this.noDelete = true;
            return this;
        }

        /**
         * Request periodic progress notifications while there are no events.
         *
         * @return builder
         */
        public Builder withProgressNotify() {
            this.progressNotify = true;
            return this;
        }

        public WatchOption build() {
            return new WatchOption(endKey, prefix, all, startRevision, prevKV, noPut, noDelete, progressNotify);
        }
    }
}
