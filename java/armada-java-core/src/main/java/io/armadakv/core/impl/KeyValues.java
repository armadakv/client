/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.KeyValue;
import mvcc.v1.Mvcc;

final class KeyValues {

    private KeyValues() {
    }

    static KeyValue from(Mvcc.KeyValue kv) {
        return new KeyValue(ByteSequence.from(kv.getKey()), ByteSequence.from(kv.getValue()), kv.getCreateRevision(), kv.getModRevision());
    }
}
