/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.api.op;

import com.google.protobuf.ByteString;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.Txn;
import mvcc.v1.Mvcc.Compare;

/**
 * Cmp target used in {@link Txn}.
 */
public abstract class CmpTarget<T> {

    /**
     * Cmp on the <i>value</i>.
     *
     * @param value the value to compare
     * @return the value compare target
     */
    public static ValueCmpTarget value(ByteSequence value) {
        return new ValueCmpTarget(ByteString.copyFrom(value.getBytes()));
    }

    /**
     * Cmp on the <i>creation revision</i>, the revision at which the current incarnation of the key was created.
     * A missing key has creation revision 0, so {@code createRevision(0)} with {@link Cmp.Op#EQUAL} holds only
     * when the key does not exist, and with {@link Cmp.Op#GREATER} only when it does.
     *
     * @param revision the revision to compare
     * @return the creation revision compare target
     */
    public static CreateRevisionCmpTarget createRevision(long revision) {
        return new CreateRevisionCmpTarget(revision);
    }

    /**
     * Cmp on the <i>modification revision</i>, the revision of the last write to the key. A missing key has
     * modification revision 0. Use {@code modRevision(kv.modRevision())} with {@link Cmp.Op#EQUAL} to write only
     * if the key has not changed since it was read.
     *
     * @param revision the revision to compare
     * @return the modification revision compare target
     */
    public static ModRevisionCmpTarget modRevision(long revision) {
        return new ModRevisionCmpTarget(revision);
    }

    private final Compare.CompareTarget target;
    private final T targetValue;

    protected CmpTarget(Compare.CompareTarget target, T targetValue) {
        this.target = target;
        this.targetValue = targetValue;
    }

    /**
     * Get the compare target used for this compare.
     *
     * @return the compare target used for this compare
     */
    public Compare.CompareTarget getTarget() {
        return target;
    }

    /**
     * Get the compare target value of this compare.
     *
     * @return the compare target value of this compare.
     */
    public T getTargetValue() {
        return targetValue;
    }


    public static final class ValueCmpTarget extends CmpTarget<ByteString> {

        ValueCmpTarget(ByteString targetValue) {
            super(Compare.CompareTarget.VALUE, targetValue);
        }
    }

    /**
     * Creation revision compare target, see {@link CmpTarget#createRevision(long)}.
     */
    public static final class CreateRevisionCmpTarget extends CmpTarget<Long> {

        CreateRevisionCmpTarget(long targetValue) {
            super(Compare.CompareTarget.CREATE, targetValue);
        }
    }

    /**
     * Modification revision compare target, see {@link CmpTarget#modRevision(long)}.
     */
    public static final class ModRevisionCmpTarget extends CmpTarget<Long> {

        ModRevisionCmpTarget(long targetValue) {
            super(Compare.CompareTarget.MOD, targetValue);
        }
    }

}
