/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.options;

import java.util.concurrent.TimeUnit;

/**
 * The options for put operation.
 */
public final class PutOption {
    public static final PutOption DEFAULT = builder().build();

    private final boolean prevKV;
    private final long timeout;
    private final TimeUnit timeoutUnit;

    private PutOption(boolean prevKV, long timeout, TimeUnit timeoutUnit) {
        this.prevKV = prevKV;
        this.timeout = timeout;
        this.timeoutUnit = timeoutUnit;
    }

    public static Builder builder() {
        return new Builder();
    }

    /**
     * Get the previous KV.
     *
     * @return the prevKV
     */
    public boolean getPrevKV() {
        return this.prevKV;
    }

    public long getTimeout() {
        return timeout;
    }

    public TimeUnit getTimeoutUnit() {
        return timeoutUnit;
    }

    /**
     * Builder to construct a put option.
     */
    public static final class Builder {

        private boolean prevKV = false;
        private long timeout = 30;
        private TimeUnit timeoutUnit = TimeUnit.SECONDS;

        private Builder() {
        }

        /**
         * When withPrevKV is set, put response contains previous key-value pair.
         *
         * @return builder
         */
        public Builder withPrevKV() {
            this.prevKV = true;
            return this;
        }

        /**
         * Sets the operation timeout.
         *
         * @param amount timeout value.
         * @param unit   unit for value provided.
         * @return builder
         */
        public Builder withTimeout(long amount, TimeUnit unit) {
            this.timeout = amount;
            this.timeoutUnit = unit;
            return this;
        }

        /**
         * build the put option.
         *
         * @return the put option
         */
        public PutOption build() {
            return new PutOption(this.prevKV, this.timeout, this.timeoutUnit);
        }

    }
}
