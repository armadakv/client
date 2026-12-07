/*
 * Copyright Armada Contributors
 */

package io.armadakv.core.api.op;

import com.google.protobuf.ByteString;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.options.OptionsUtil;
import mvcc.v1.Mvcc.Compare;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class CmpTest {

    @Test
    void valueCompare() {
        Compare compare = new Cmp(bytes("k"), Cmp.Op.EQUAL, CmpTarget.value(bytes("v"))).toCompare();

        assertThat(compare).isEqualTo(Compare.newBuilder()
                .setKey(ByteString.copyFromUtf8("k"))
                .setTarget(Compare.CompareTarget.VALUE)
                .setResult(Compare.CompareResult.EQUAL)
                .setValue(ByteString.copyFromUtf8("v"))
                .build());
    }

    @Test
    void createRevisionInsertIfAbsent() {
        Compare compare = new Cmp(bytes("k"), Cmp.Op.EQUAL, CmpTarget.createRevision(0)).toCompare();

        assertThat(compare.getTarget()).isEqualTo(Compare.CompareTarget.CREATE);
        assertThat(compare.getResult()).isEqualTo(Compare.CompareResult.EQUAL);
        assertThat(compare.getTargetUnionCase()).isEqualTo(Compare.TargetUnionCase.CREATE_REVISION);
        assertThat(compare.getCreateRevision()).isZero();
        assertThat(compare.getRangeEnd()).isEmpty();
    }

    @Test
    void createRevisionExists() {
        Compare compare = new Cmp(bytes("k"), Cmp.Op.GREATER, CmpTarget.createRevision(0)).toCompare();

        assertThat(compare.getTarget()).isEqualTo(Compare.CompareTarget.CREATE);
        assertThat(compare.getResult()).isEqualTo(Compare.CompareResult.GREATER);
        assertThat(compare.getTargetUnionCase()).isEqualTo(Compare.TargetUnionCase.CREATE_REVISION);
    }

    @Test
    void modRevisionCompareAndSwap() {
        Compare compare = new Cmp(bytes("k"), Cmp.Op.EQUAL, CmpTarget.modRevision(42)).toCompare();

        assertThat(compare).isEqualTo(Compare.newBuilder()
                .setKey(ByteString.copyFromUtf8("k"))
                .setTarget(Compare.CompareTarget.MOD)
                .setResult(Compare.CompareResult.EQUAL)
                .setModRevision(42)
                .build());
    }

    @Test
    void modRevisionRange() {
        Compare compare = new Cmp(bytes("a"), bytes("c"), Cmp.Op.LESS, CmpTarget.modRevision(10)).toCompare();

        assertThat(compare).isEqualTo(Compare.newBuilder()
                .setKey(ByteString.copyFromUtf8("a"))
                .setRangeEnd(ByteString.copyFromUtf8("c"))
                .setTarget(Compare.CompareTarget.MOD)
                .setResult(Compare.CompareResult.LESS)
                .setModRevision(10)
                .build());
    }

    @Test
    void createRevisionPrefix() {
        Compare compare = new Cmp(bytes("pref/"), OptionsUtil.prefixEndOf(bytes("pref/")), Cmp.Op.NOT_EQUAL,
                CmpTarget.createRevision(5)).toCompare();

        assertThat(compare.getRangeEnd().toStringUtf8()).isEqualTo("pref0");
        assertThat(compare.getTarget()).isEqualTo(Compare.CompareTarget.CREATE);
        assertThat(compare.getResult()).isEqualTo(Compare.CompareResult.NOT_EQUAL);
        assertThat(compare.getCreateRevision()).isEqualTo(5);
    }

    @Test
    void nullRangeEndComparesSingleKey() {
        Compare compare = new Cmp(bytes("k"), null, Cmp.Op.EQUAL, CmpTarget.modRevision(1)).toCompare();

        assertThat(compare.getRangeEnd()).isEmpty();
    }

    @Test
    void existsKey() {
        Compare compare = Cmp.exists(bytes("k")).toCompare();

        assertThat(compare).isEqualTo(Compare.newBuilder()
                .setKey(ByteString.copyFromUtf8("k"))
                .setTarget(Compare.CompareTarget.VALUE)
                .build());
        assertThat(compare.getTargetUnionCase()).isEqualTo(Compare.TargetUnionCase.TARGETUNION_NOT_SET);
    }

    @Test
    void existsRange() {
        Compare compare = Cmp.exists(bytes("pref/"), OptionsUtil.prefixEndOf(bytes("pref/"))).toCompare();

        assertThat(compare).isEqualTo(Compare.newBuilder()
                .setKey(ByteString.copyFromUtf8("pref/"))
                .setRangeEnd(ByteString.copyFromUtf8("pref0"))
                .setTarget(Compare.CompareTarget.VALUE)
                .build());
    }

    @Test
    void rejectsMissingArguments() {
        assertThatThrownBy(() -> new Cmp(null, Cmp.Op.EQUAL, CmpTarget.modRevision(1)))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new Cmp(bytes("k"), null, CmpTarget.modRevision(1)))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new Cmp(bytes("k"), Cmp.Op.EQUAL, null))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> Cmp.exists(null))
                .isInstanceOf(IllegalArgumentException.class);
    }

    private static ByteSequence bytes(String value) {
        return ByteSequence.fromUtf8String(value);
    }
}
