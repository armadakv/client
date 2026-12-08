/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.api.op;

import com.google.protobuf.ByteString;
import io.armadakv.core.Preconditions;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.Txn;
import io.armadakv.core.options.OptionsUtil;
import mvcc.v1.Mvcc.Compare;

/**
 * The compare predicate in {@link Txn}.
 *
 * <p>
 * A predicate compares a stored field of the key (the left-hand side) to the operand of its {@link CmpTarget}
 * (the right-hand side), for example the value, {@link CmpTarget#createRevision(long) creation revision} or
 * {@link CmpTarget#modRevision(long) modification revision}. A missing key has revision 0 and never matches a
 * value comparison.
 *
 * <p>
 * A predicate with a range end compares every live key in the range {@code [key, rangeEnd)} and holds only if it
 * holds for each of them; use {@link OptionsUtil#prefixEndOf(ByteSequence)} as the range end to compare all keys
 * with a prefix. On an empty range, a revision comparison is evaluated once against revision 0 and a value
 * comparison fails.
 *
 * <p>
 * {@link #exists(ByteSequence)} and {@link #exists(ByteSequence, ByteSequence)} build an existence check, which
 * holds when the key, or at least one key in the range, exists.
 */
public class Cmp {

    public enum Op {
        EQUAL, GREATER, LESS, NOT_EQUAL
    }

    private final ByteString key;
    private final ByteString rangeEnd;
    private final Op op;
    private final CmpTarget<?> target;

    /**
     * Compare a single key.
     *
     * @param key       the key to compare
     * @param compareOp the comparison operator
     * @param target    the compared field and the operand
     */
    public Cmp(ByteSequence key, Op compareOp, CmpTarget<?> target) {
        this(key, null, compareOp, target);
    }

    /**
     * Compare every live key in the range {@code [key, rangeEnd)}. A {@code null} or empty range end compares
     * {@code key} alone.
     *
     * @param key       the first key of the range
     * @param rangeEnd  the end of the range, exclusive; {@link OptionsUtil#prefixEndOf(ByteSequence)} for a prefix
     * @param compareOp the comparison operator
     * @param target    the compared field and the operand
     */
    public Cmp(ByteSequence key, ByteSequence rangeEnd, Op compareOp, CmpTarget<?> target) {
        this(key, rangeEnd, compareOp, target, true);
    }

    private Cmp(ByteSequence key, ByteSequence rangeEnd, Op compareOp, CmpTarget<?> target, boolean requireTarget) {
        Preconditions.checkArgument(key != null, "key must not be null");
        if (requireTarget) {
            Preconditions.checkArgument(compareOp != null, "compareOp must not be null");
            Preconditions.checkArgument(target != null, "target must not be null");
        }
        this.key = ByteString.copyFrom(key.getBytes());
        this.rangeEnd = rangeEnd == null ? ByteString.EMPTY : ByteString.copyFrom(rangeEnd.getBytes());
        this.op = compareOp;
        this.target = target;
    }

    /**
     * Existence check that holds when {@code key} exists.
     *
     * @param key the key to check
     * @return the existence predicate
     */
    public static Cmp exists(ByteSequence key) {
        return exists(key, null);
    }

    /**
     * Existence check that holds when at least one key in the range {@code [key, rangeEnd)} exists. A {@code null}
     * or empty range end checks {@code key} alone.
     *
     * @param key      the first key of the range
     * @param rangeEnd the end of the range, exclusive; {@link OptionsUtil#prefixEndOf(ByteSequence)} for a prefix
     * @return the existence predicate
     */
    public static Cmp exists(ByteSequence key, ByteSequence rangeEnd) {
        return new Cmp(key, rangeEnd, null, null, false);
    }

    protected Compare toCompare() {
        Compare.Builder compareBuilder = Compare.newBuilder().setKey(this.key).setRangeEnd(this.rangeEnd);
        if (this.target == null) {
            // A VALUE compare without an operand is the server's existence check.
            return compareBuilder.setTarget(Compare.CompareTarget.VALUE).build();
        }

        switch (this.op) {
            case EQUAL:
                compareBuilder.setResult(Compare.CompareResult.EQUAL);
                break;
            case GREATER:
                compareBuilder.setResult(Compare.CompareResult.GREATER);
                break;
            case LESS:
                compareBuilder.setResult(Compare.CompareResult.LESS);
                break;
            case NOT_EQUAL:
                compareBuilder.setResult(Compare.CompareResult.NOT_EQUAL);
                break;
            default:
                throw new IllegalArgumentException("Unexpected compare type (" + this.op + ")");
        }

        Compare.CompareTarget target = this.target.getTarget();
        Object value = this.target.getTargetValue();

        compareBuilder.setTarget(target);
        switch (target) {
            case VALUE:
                compareBuilder.setValue((ByteString) value);
                break;
            case CREATE:
                compareBuilder.setCreateRevision((Long) value);
                break;
            case MOD:
                compareBuilder.setModRevision((Long) value);
                break;
            default:
                throw new IllegalArgumentException("Unexpected target type (" + target + ")");
        }

        return compareBuilder.build();
    }
}
