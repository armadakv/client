/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import armada.v1.ClusterGrpc;
import armada.v1.DeleteRangeRequest;
import armada.v1.KVGrpc;
import armada.v1.Member;
import armada.v1.MemberListRequest;
import armada.v1.MemberListResponse;
import armada.v1.PutRequest;
import armada.v1.RangeRequest;
import armada.v1.RangeResponse;
import armada.v1.ResponseHeader;
import armada.v1.TxnRequest;
import armada.v1.WatchCreateRequest;
import armada.v1.WatchGrpc;
import armada.v1.WatchRequest;
import com.google.protobuf.ByteString;
import io.armadakv.core.CompactedException;
import io.armadakv.core.RetryConfig;
import io.armadakv.core.WatchException;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.DeleteResponse;
import io.armadakv.core.api.GetResponse;
import io.armadakv.core.api.PutResponse;
import io.armadakv.core.api.TxnResponse;
import io.armadakv.core.api.WatchEvent;
import io.armadakv.core.api.WatchResponse;
import io.armadakv.core.api.op.Cmp;
import io.armadakv.core.api.op.CmpTarget;
import io.armadakv.core.api.op.Op;
import io.armadakv.core.encoding.SnappyCodec;
import io.armadakv.core.options.DeleteOption;
import io.armadakv.core.options.GetOption;
import io.armadakv.core.options.OptionsUtil;
import io.armadakv.core.options.PutOption;
import io.armadakv.core.options.WatchOption;
import io.grpc.Codec;
import io.grpc.CompressorRegistry;
import io.grpc.DecompressorRegistry;
import io.grpc.ManagedChannel;
import io.grpc.Server;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.StreamObserver;
import io.grpc.inprocess.InProcessChannelBuilder;
import io.grpc.inprocess.InProcessServerBuilder;
import io.grpc.util.MutableHandlerRegistry;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import mvcc.v1.Mvcc;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.json.JsonMapper;

import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class CoreConformanceTest {

    private KVImpl kvClient;
    private ClusterImpl clusterClient;
    private WatchImpl watchClient;
    private CoreConformanceFixture fixture;
    private ManagedChannel channel;
    private Server server;
    private MutableHandlerRegistry serviceRegistry;

    @BeforeEach
    void setUp() throws IOException {
        String serverName = UUID.randomUUID().toString();
        serviceRegistry = new MutableHandlerRegistry();

        var compressorRegistry = CompressorRegistry.newEmptyInstance();
        compressorRegistry.register(Codec.Identity.NONE);
        compressorRegistry.register(SnappyCodec.INSTANCE);

        var decompressorRegistry = DecompressorRegistry.emptyInstance()
                .with(Codec.Identity.NONE, false)
                .with(SnappyCodec.INSTANCE, true);

        server = InProcessServerBuilder.forName(serverName)
                .fallbackHandlerRegistry(serviceRegistry)
                .compressorRegistry(compressorRegistry)
                .decompressorRegistry(decompressorRegistry)
                .directExecutor()
                .build()
                .start();

        channel = InProcessChannelBuilder.forName(serverName)
                .compressorRegistry(compressorRegistry)
                .decompressorRegistry(decompressorRegistry)
                .directExecutor()
                .build();

        kvClient = new KVImpl(channel, RetryConfig.NO_RETRY);
        clusterClient = new ClusterImpl(channel, RetryConfig.NO_RETRY);
        watchClient = new WatchImpl(channel, RetryConfig.NO_RETRY);
        fixture = CoreConformanceFixture.load();
    }

    @AfterEach
    void tearDown() throws Exception {
        channel.shutdownNow();
        server.shutdownNow();
        channel.awaitTermination(1, TimeUnit.MINUTES);
        server.awaitTermination(1, TimeUnit.MINUTES);
    }

    @Test
    void getDefaultScenario() {
        var scenario = fixture.scenarios().getDefault();
        var stub = new KVConformanceStub();
        stub.rangeResponse = RangeResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .addAllKvs(kvList(scenario.response().kvs()))
                .setCount(scenario.response().count())
                .build();
        serviceRegistry.addService(stub);

        GetResponse response = kvClient.get(bytes(scenario.table()), bytes(scenario.key()));

        assertThat(stub.lastRangeRequest.getTable().toStringUtf8()).isEqualTo(scenario.table());
        assertThat(stub.lastRangeRequest.getKey().toStringUtf8()).isEqualTo(scenario.key());
        assertThat(stub.lastRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertThat(stub.lastRangeRequest.getLimit()).isEqualTo(scenario.expectedRequest().limit());
        assertThat(stub.lastRangeRequest.getLinearizable()).isEqualTo(scenario.expectedRequest().linearizable());
        assertThat(stub.lastRangeRequest.getKeysOnly()).isEqualTo(scenario.expectedRequest().keysOnly());
        assertThat(stub.lastRangeRequest.getCountOnly()).isEqualTo(scenario.expectedRequest().countOnly());

        assertThat(response.header().getRevision()).isEqualTo(scenario.response().header().revision());
        assertThat(response.kvs()).hasSize(1);
        assertThat(response.kvs().get(0).key().toString()).isEqualTo(scenario.response().kvs().get(0).key());
        assertThat(response.kvs().get(0).value().toString()).isEqualTo(scenario.response().kvs().get(0).value());
        assertThat(response.count()).isEqualTo(scenario.response().count());
    }

    @Test
    void getPrefixKeysOnlyScenario() {
        var scenario = fixture.scenarios().getPrefixKeysOnly();
        var stub = new KVConformanceStub();
        stub.rangeResponse = RangeResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .setCount(scenario.response().count())
                .setMore(scenario.response().more())
                .build();
        serviceRegistry.addService(stub);

        GetResponse response = kvClient.get(
                bytes(scenario.table()),
                bytes(scenario.key()),
                GetOption.builder()
                        .isPrefix(scenario.options().prefix())
                        .withSerializable(scenario.options().serializable())
                        .withKeysOnly(scenario.options().keysOnly())
                        .withLimit(scenario.options().limit())
                        .build()
        );

        assertThat(stub.lastRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertThat(stub.lastRangeRequest.getLimit()).isEqualTo(scenario.expectedRequest().limit());
        assertThat(stub.lastRangeRequest.getLinearizable()).isEqualTo(scenario.expectedRequest().linearizable());
        assertThat(stub.lastRangeRequest.getKeysOnly()).isEqualTo(scenario.expectedRequest().keysOnly());
        assertThat(response.count()).isEqualTo(scenario.response().count());
        assertThat(response.more()).isEqualTo(scenario.response().more());
    }

    @Test
    void getCountOnlyRangeScenario() {
        var scenario = fixture.scenarios().getCountOnlyRange();
        var stub = new KVConformanceStub();
        stub.rangeResponse = RangeResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .setCount(scenario.response().count())
                .build();
        serviceRegistry.addService(stub);

        GetResponse response = kvClient.get(
                bytes(scenario.table()),
                bytes(scenario.key()),
                GetOption.builder()
                        .withRange(bytes(scenario.options().rangeEnd()))
                        .withCountOnly(scenario.options().countOnly())
                        .build()
        );

        assertThat(stub.lastRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertThat(stub.lastRangeRequest.getCountOnly()).isEqualTo(scenario.expectedRequest().countOnly());
        assertThat(stub.lastRangeRequest.getLinearizable()).isEqualTo(scenario.expectedRequest().linearizable());
        assertThat(response.count()).isEqualTo(scenario.response().count());
        assertThat(response.kvs()).isEmpty();
    }

    @Test
    void getRevisionFiltersScenario() {
        var scenario = fixture.scenarios().getRevisionFilters();
        var stub = new KVConformanceStub();
        stub.rangeResponse = RangeResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .addAllKvs(kvList(scenario.response().kvs()))
                .setCount(scenario.response().count())
                .build();
        serviceRegistry.addService(stub);

        GetResponse response = kvClient.get(bytes(scenario.table()), bytes(scenario.key()), revisionFilterOption(scenario.options()));

        assertThat(stub.lastRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertThat(stub.lastRangeRequest.getLinearizable()).isEqualTo(scenario.expectedRequest().linearizable());
        assertRevisionFilters(stub.lastRangeRequest, scenario.expectedRequest());
        assertThat(response.count()).isEqualTo(scenario.response().count());
    }

    @Test
    void getAndIterateMapMoreFlag() {
        var stub = new KVConformanceStub();
        stub.rangeResponse = RangeResponse.newBuilder().setHeader(header(3)).setCount(5).setMore(true).build();
        stub.iterateResponses = List.of(
                RangeResponse.newBuilder().setHeader(header(3)).setCount(5).setMore(true).build(),
                RangeResponse.newBuilder().setHeader(header(3)).setCount(5).build());
        serviceRegistry.addService(stub);

        assertThat(kvClient.get(bytes("table"), bytes("key"), GetOption.builder().withLimit(1).build()).more()).isTrue();
        assertThat(kvClient.iterate(bytes("table"), bytes("key")).map(GetResponse::more).toList())
                .containsExactly(true, false);
    }

    @Test
    void iterateRevisionFiltersScenario() {
        var scenario = fixture.scenarios().iterateRevisionFilters();
        var stub = new KVConformanceStub();
        stub.iterateResponses = scenario.responseChunks().stream()
                .map(chunk -> RangeResponse.newBuilder()
                        .setHeader(header(chunk.header().revision()))
                        .addAllKvs(kvList(chunk.kvs()))
                        .setCount(chunk.count())
                        .build())
                .toList();
        serviceRegistry.addService(stub);

        var responses = kvClient.iterate(bytes(scenario.table()), bytes(scenario.key()), revisionFilterOption(scenario.options())).toList();

        assertThat(stub.lastIterateRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertRevisionFilters(stub.lastIterateRangeRequest, scenario.expectedRequest());
        assertThat(responses).hasSize(scenario.responseChunks().size());
    }

    private static GetOption revisionFilterOption(RangeOptions options) {
        return GetOption.builder()
                .isPrefix(options.prefix())
                .withSerializable(options.serializable())
                .withMinModRevision(options.minModRevision())
                .withMaxModRevision(options.maxModRevision())
                .withMinCreateRevision(options.minCreateRevision())
                .withMaxCreateRevision(options.maxCreateRevision())
                .build();
    }

    private static void assertRevisionFilters(RangeRequest request, RangeExpectedRequest expected) {
        assertThat(request.getMinModRevision()).isEqualTo(expected.minModRevision());
        assertThat(request.getMaxModRevision()).isEqualTo(expected.maxModRevision());
        assertThat(request.getMinCreateRevision()).isEqualTo(expected.minCreateRevision());
        assertThat(request.getMaxCreateRevision()).isEqualTo(expected.maxCreateRevision());
    }

    @Test
    void iteratePrefixScenario() {
        var scenario = fixture.scenarios().iteratePrefix();
        var stub = new KVConformanceStub();
        stub.iterateResponses = scenario.responseChunks().stream()
                .map(chunk -> RangeResponse.newBuilder()
                        .setHeader(header(chunk.header().revision()))
                        .addAllKvs(kvList(chunk.kvs()))
                        .setCount(chunk.count())
                        .build())
                .toList();
        serviceRegistry.addService(stub);

        var responses = kvClient.iterate(
                bytes(scenario.table()),
                bytes(scenario.key()),
                GetOption.builder()
                        .isPrefix(scenario.options().prefix())
                        .withSerializable(scenario.options().serializable())
                        .withLimit(scenario.options().limit())
                        .build()
        ).toList();

        assertThat(stub.lastIterateRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertThat(stub.lastIterateRangeRequest.getLimit()).isEqualTo(scenario.expectedRequest().limit());
        assertThat(stub.lastIterateRangeRequest.getLinearizable()).isEqualTo(scenario.expectedRequest().linearizable());
        assertThat(responses).hasSize(scenario.responseChunks().size());
        assertThat(responses.get(0).kvs().get(0).key().toString()).isEqualTo(scenario.responseChunks().get(0).kvs().get(0).key());
        assertThat(responses.get(1).kvs().get(0).key().toString()).isEqualTo(scenario.responseChunks().get(1).kvs().get(0).key());
    }

    @Test
    void putPrevKvScenario() {
        var scenario = fixture.scenarios().putPrevKV();
        var stub = new KVConformanceStub();
        stub.putResponse = armada.v1.PutResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .setPrevKv(keyValue(scenario.response().prevKv()))
                .build();
        serviceRegistry.addService(stub);

        PutResponse response = kvClient.put(
                bytes(scenario.table()),
                bytes(scenario.key()),
                bytes(scenario.value()),
                PutOption.builder().withPrevKV().build()
        );

        assertThat(stub.lastPutRequest.getPrevKv()).isEqualTo(scenario.expectedRequest().prevKV());
        assertThat(response.prev().key().toString()).isEqualTo(scenario.response().prevKv().key());
        assertThat(response.prev().value().toString()).isEqualTo(scenario.response().prevKv().value());
    }

    @Test
    void deletePrefixPrevKvScenario() {
        var scenario = fixture.scenarios().deletePrefixPrevKV();
        var stub = new KVConformanceStub();
        stub.deleteResponse = armada.v1.DeleteRangeResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .setDeleted(scenario.response().deleted())
                .addAllPrevKvs(kvList(scenario.response().prevKvs()))
                .build();
        serviceRegistry.addService(stub);

        DeleteResponse response = kvClient.delete(
                bytes(scenario.table()),
                bytes(scenario.key()),
                DeleteOption.builder().isPrefix(scenario.options().prefix()).withPrevKV(scenario.options().prevKV()).build()
        );

        assertThat(stub.lastDeleteRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertThat(stub.lastDeleteRangeRequest.getPrevKv()).isEqualTo(scenario.expectedRequest().prevKV());
        assertThat(response.deleted()).isEqualTo(scenario.response().deleted());
        assertThat(response.prevKv().get(0).key().toString()).isEqualTo(scenario.response().prevKvs().get(0).key());
    }

    @Test
    void deleteRangeScenario() {
        var scenario = fixture.scenarios().deleteRange();
        var stub = new KVConformanceStub();
        stub.deleteResponse = armada.v1.DeleteRangeResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .setDeleted(scenario.response().deleted())
                .build();
        serviceRegistry.addService(stub);

        DeleteResponse response = kvClient.delete(
                bytes(scenario.table()),
                bytes(scenario.key()),
                DeleteOption.builder().withRange(bytes(scenario.options().rangeEnd())).build()
        );

        assertThat(stub.lastDeleteRangeRequest.getRangeEnd().toStringUtf8()).isEqualTo(scenario.expectedRequest().rangeEnd());
        assertThat(stub.lastDeleteRangeRequest.getPrevKv()).isEqualTo(scenario.expectedRequest().prevKV());
        assertThat(response.deleted()).isEqualTo(scenario.response().deleted());
    }

    @Test
    void txnCompareAndOpsScenario() {
        var scenario = fixture.scenarios().txnCompareAndOps();
        var stub = new KVConformanceStub();
        stub.txnResponse = armada.v1.TxnResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .setSucceeded(scenario.response().succeeded())
                .addResponses(mvcc.v1.Mvcc.ResponseOp.newBuilder()
                        .setResponsePut(mvcc.v1.Mvcc.ResponseOp.Put.newBuilder().setPrevKv(keyValue(scenario.response().responses().get(0).prevKv())).build())
                        .build())
                .addResponses(mvcc.v1.Mvcc.ResponseOp.newBuilder()
                        .setResponseDeleteRange(mvcc.v1.Mvcc.ResponseOp.DeleteRange.newBuilder()
                                .setDeleted(scenario.response().responses().get(1).deleted())
                                .addAllPrevKvs(kvList(scenario.response().responses().get(1).prevKvs()))
                                .build())
                        .build())
                .build();
        serviceRegistry.addService(stub);

        TxnResponse response = kvClient.txn(bytes(scenario.table()))
                .If(new Cmp(bytes(scenario.compare().key()), Cmp.Op.valueOf(scenario.compare().result()), CmpTarget.value(bytes(scenario.compare().value()))))
                .Then(
                        Op.put(bytes(scenario.success().get(0).key()), bytes(scenario.success().get(0).value()), PutOption.builder().withPrevKV().build()),
                        Op.delete(bytes(scenario.success().get(1).key()), DeleteOption.builder().withPrevKV(true).build()))
                .Else(Op.get(bytes(scenario.failure().get(0).key()), GetOption.DEFAULT))
                .commit();

        assertThat(stub.lastTxnRequest.getCompareList()).hasSize(1);
        assertThat(stub.lastTxnRequest.getCompare(0).getKey().toStringUtf8()).isEqualTo(scenario.compare().key());
        assertThat(stub.lastTxnRequest.getCompare(0).getValue().toStringUtf8()).isEqualTo(scenario.compare().value());
        assertThat(stub.lastTxnRequest.getSuccessList()).hasSize(scenario.success().size());
        assertThat(stub.lastTxnRequest.getFailureList()).hasSize(scenario.failure().size());
        assertThat(stub.lastTxnRequest.getSuccess(0).getRequestPut().getPrevKv()).isEqualTo(scenario.success().get(0).prevKV());
        assertThat(stub.lastTxnRequest.getSuccess(1).getRequestDeleteRange().getPrevKv()).isEqualTo(scenario.success().get(1).prevKV());

        assertThat(response.succeeded()).isEqualTo(scenario.response().succeeded());
        assertThat(response.responses()).hasSize(scenario.response().responses().size());
        assertThat(response.responses().get(0).hasResponsePut()).isTrue();
        assertThat(response.responses().get(1).hasResponseDeleteRange()).isTrue();
    }

    @Test
    void txnGetRevisionFiltersScenario() {
        var scenario = fixture.scenarios().txnGetRevisionFilters();
        var stub = new KVConformanceStub();
        stub.txnResponse = armada.v1.TxnResponse.newBuilder().setSucceeded(true).build();
        serviceRegistry.addService(stub);

        var options = scenario.options();
        kvClient.txn(bytes(scenario.table()))
                .Then(Op.get(bytes(scenario.key()), GetOption.builder()
                        .isPrefix(options.prefix())
                        .withKeysOnly(options.keysOnly())
                        .withLimit(options.limit())
                        .withMinModRevision(options.minModRevision())
                        .withMaxModRevision(options.maxModRevision())
                        .withMinCreateRevision(options.minCreateRevision())
                        .withMaxCreateRevision(options.maxCreateRevision())
                        .build()))
                .commit();

        assertThat(stub.lastTxnRequest.getSuccessList()).hasSize(1);
        var range = stub.lastTxnRequest.getSuccess(0).getRequestRange();
        var expected = scenario.expectedRequest();
        assertThat(range.getRangeEnd().toStringUtf8()).isEqualTo(expected.rangeEnd());
        assertThat(range.getLimit()).isEqualTo(expected.limit());
        assertThat(range.getKeysOnly()).isEqualTo(expected.keysOnly());
        assertThat(range.getCountOnly()).isEqualTo(expected.countOnly());
        assertThat(range.getMinModRevision()).isEqualTo(expected.minModRevision());
        assertThat(range.getMaxModRevision()).isEqualTo(expected.maxModRevision());
        assertThat(range.getMinCreateRevision()).isEqualTo(expected.minCreateRevision());
        assertThat(range.getMaxCreateRevision()).isEqualTo(expected.maxCreateRevision());
    }

    @Test
    void txnFailureOpsScenario() {
        var scenario = fixture.scenarios().txnFailureOps();
        var stub = new KVConformanceStub();
        stub.txnResponse = armada.v1.TxnResponse.newBuilder()
                .setHeader(header(scenario.response().header().revision()))
                .setSucceeded(scenario.response().succeeded())
                .addResponses(mvcc.v1.Mvcc.ResponseOp.newBuilder()
                        .setResponseRange(mvcc.v1.Mvcc.ResponseOp.Range.newBuilder().build())
                        .build())
                .addResponses(mvcc.v1.Mvcc.ResponseOp.newBuilder()
                        .setResponseDeleteRange(mvcc.v1.Mvcc.ResponseOp.DeleteRange.newBuilder()
                                .setDeleted(scenario.response().responses().get(1).deleted())
                                .addAllPrevKvs(kvList(scenario.response().responses().get(1).prevKvs()))
                                .build())
                        .build())
                .build();
        serviceRegistry.addService(stub);

        TxnResponse response = kvClient.txn(bytes(scenario.table()))
                .If(new Cmp(bytes(scenario.compare().key()), Cmp.Op.valueOf(scenario.compare().result()), CmpTarget.value(bytes(scenario.compare().value()))))
                .Then(Op.put(bytes(scenario.success().get(0).key()), bytes(scenario.success().get(0).value()), PutOption.builder().withPrevKV().build()))
                .Else(
                        Op.get(bytes(scenario.failure().get(0).key()), GetOption.DEFAULT),
                        Op.delete(bytes(scenario.failure().get(1).key()), DeleteOption.builder().withPrevKV(scenario.failure().get(1).prevKV()).build()))
                .commit();

        assertThat(stub.lastTxnRequest.getSuccessList()).hasSize(scenario.success().size());
        assertThat(stub.lastTxnRequest.getFailureList()).hasSize(scenario.failure().size());
        assertThat(stub.lastTxnRequest.getFailure(0).hasRequestRange()).isTrue();
        assertThat(stub.lastTxnRequest.getFailure(1).getRequestDeleteRange().getPrevKv()).isEqualTo(scenario.failure().get(1).prevKV());
        assertThat(response.succeeded()).isFalse();
        assertThat(response.responses()).hasSize(scenario.response().responses().size());
        assertThat(response.responses().get(0).hasResponseRange()).isTrue();
        assertThat(response.responses().get(1).hasResponseDeleteRange()).isTrue();
    }

    @Test
    void txnCompareTargetsScenario() {
        var scenario = fixture.scenarios().txnCompareTargets();
        assertThat(scenario.cases()).isNotEmpty();
        var stub = new KVConformanceStub();
        stub.txnResponse = armada.v1.TxnResponse.newBuilder().setSucceeded(true).build();
        serviceRegistry.addService(stub);

        for (TxnTargetCase c : scenario.cases()) {
            kvClient.txn(bytes(scenario.table())).If(conformanceCmp(c)).commit();

            assertThat(stub.lastTxnRequest.getTable().toStringUtf8()).as(c.name()).isEqualTo(scenario.table());
            assertThat(stub.lastTxnRequest.getCompareList()).as(c.name()).hasSize(1);
            Mvcc.Compare compare = stub.lastTxnRequest.getCompare(0);
            var expected = c.expected();
            assertThat(compare.getKey().toStringUtf8()).as(c.name() + " key").isEqualTo(c.key());
            assertThat(compare.getRangeEnd().toStringUtf8()).as(c.name() + " range end").isEqualTo(expected.rangeEnd());
            assertThat(compare.getTarget().name()).as(c.name() + " target").isEqualTo(expected.target());
            assertThat(compare.getResult().name()).as(c.name() + " result").isEqualTo(expected.result());
            switch (expected.targetUnion()) {
                case "none" -> assertThat(compare.getTargetUnionCase()).as(c.name() + " target union")
                        .isEqualTo(Mvcc.Compare.TargetUnionCase.TARGETUNION_NOT_SET);
                case "value" -> {
                    assertThat(compare.getTargetUnionCase()).as(c.name() + " target union").isEqualTo(Mvcc.Compare.TargetUnionCase.VALUE);
                    assertThat(compare.getValue().toStringUtf8()).as(c.name() + " value").isEqualTo(expected.value());
                }
                case "createRevision" -> {
                    assertThat(compare.getTargetUnionCase()).as(c.name() + " target union").isEqualTo(Mvcc.Compare.TargetUnionCase.CREATE_REVISION);
                    assertThat(compare.getCreateRevision()).as(c.name() + " create revision").isEqualTo(expected.revision());
                }
                case "modRevision" -> {
                    assertThat(compare.getTargetUnionCase()).as(c.name() + " target union").isEqualTo(Mvcc.Compare.TargetUnionCase.MOD_REVISION);
                    assertThat(compare.getModRevision()).as(c.name() + " mod revision").isEqualTo(expected.revision());
                }
                default -> throw new IllegalArgumentException("unknown expected target union " + expected.targetUnion());
            }
        }
    }

    private static Cmp conformanceCmp(TxnTargetCase c) {
        ByteSequence key = bytes(c.key());
        ByteSequence rangeEnd = c.prefix() ? OptionsUtil.prefixEndOf(key) : c.rangeEnd() == null ? null : bytes(c.rangeEnd());
        if ("EXISTS".equals(c.target())) {
            return Cmp.exists(key, rangeEnd);
        }
        CmpTarget<?> target = switch (c.target()) {
            case "VALUE" -> CmpTarget.value(bytes(c.value()));
            case "CREATE" -> CmpTarget.createRevision(c.revision());
            case "MOD" -> CmpTarget.modRevision(c.revision());
            default -> throw new IllegalArgumentException("unknown compare target " + c.target());
        };
        return new Cmp(key, rangeEnd, Cmp.Op.valueOf(c.result()), target);
    }

    @Test
    void getUnavailableErrorScenario() {
        var scenario = fixture.scenarios().getUnavailableError();
        var stub = new KVConformanceStub();
        stub.rangeError = Status.UNAVAILABLE.asRuntimeException();
        serviceRegistry.addService(stub);

        assertThatThrownBy(() -> kvClient.get(bytes(scenario.table()), bytes(scenario.key())))
                .isInstanceOf(StatusRuntimeException.class)
                .extracting(error -> Status.fromThrowable((Throwable) error).getCode())
                .isEqualTo(Status.Code.UNAVAILABLE);
    }

    @Test
    void memberListScenario() {
        var scenario = fixture.scenarios().memberList();
        var stub = new ClusterConformanceStub();
        stub.response = MemberListResponse.newBuilder()
                .setCluster(scenario.cluster())
                .addAllMembers(scenario.members().stream()
                        .map(member -> Member.newBuilder()
                                .setId(member.id())
                                .setName(member.name())
                                .addAllPeerURLs(member.peerURLs())
                                .addAllClientURLs(member.clientURLs())
                                .build())
                        .toList())
                .build();
        serviceRegistry.addService(stub);

        var response = clusterClient.memberList();

        assertThat(response.cluster()).isEqualTo(scenario.cluster());
        assertThat(response.members()).hasSize(scenario.members().size());
        assertThat(response.members().get(0).name()).isEqualTo(scenario.members().get(0).name());
        assertThat(response.members().get(0).clientURLs()).containsExactlyElementsOf(scenario.members().get(0).clientURLs());
    }

    @Test
    @Timeout(10)
    void watchOptionsScenario() {
        runWatchScenario(fixture.scenarios().watchOptions());
    }

    @Test
    @Timeout(10)
    void watchFiltersScenario() {
        runWatchScenario(fixture.scenarios().watchFilters());
    }

    @Test
    @Timeout(10)
    void watchFragmentsScenario() {
        runWatchScenario(fixture.scenarios().watchFragments());
    }

    @Test
    @Timeout(10)
    void watchProgressResumeScenario() {
        runWatchScenario(fixture.scenarios().watchProgressResume());
    }

    @Test
    @Timeout(10)
    void watchResumeAfterEventsScenario() {
        runWatchScenario(fixture.scenarios().watchResumeAfterEvents());
    }

    @Test
    @Timeout(10)
    void watchResumeStartNowScenario() {
        runWatchScenario(fixture.scenarios().watchResumeStartNow());
    }

    @Test
    @Timeout(10)
    void watchCompactedScenario() {
        runWatchScenario(fixture.scenarios().watchCompacted());
    }

    @Test
    @Timeout(10)
    void watchCreateCanceledScenario() {
        runWatchScenario(fixture.scenarios().watchCreateCanceled());
    }

    private void runWatchScenario(WatchScenario scenario) {
        var stub = new WatchConformanceStub(scenario.streams());
        serviceRegistry.addService(stub);

        var o = scenario.options();
        var option = WatchOption.builder().isPrefix(o.prefix()).withStartRevision(o.startRevision());
        if (o.rangeEnd() != null && !o.rangeEnd().isEmpty()) {
            option.withRange(bytes(o.rangeEnd()));
        }
        if (o.prevKV()) {
            option.withPrevKV();
        }
        if (o.progressNotify()) {
            option.withProgressNotify();
        }
        if (o.filterPut()) {
            option.withNoPut();
        }
        if (o.filterDelete()) {
            option.withNoDelete();
        }

        var got = new ArrayList<WatchResponse>();
        RuntimeException gotError = null;
        try (var watcher = watchClient.watch(bytes(scenario.table()), bytes(scenario.key()), option.build())) {
            while (scenario.expectedError() != null || got.size() < scenario.expectedResponses().size()) {
                got.add(watcher.next());
            }
        } catch (WatchException | StatusRuntimeException e) {
            gotError = e;
        }

        assertThat(got).hasSize(scenario.expectedResponses().size());
        for (int i = 0; i < got.size(); i++) {
            var want = scenario.expectedResponses().get(i);
            assertThat(got.get(i).header().getRevision()).isEqualTo(want.revision());
            assertThat(got.get(i).isProgressNotify()).isEqualTo(want.progressNotify());
            assertThat(got.get(i).events()).hasSize(want.events().size());
            for (int j = 0; j < want.events().size(); j++) {
                assertWatchEvent(got.get(i).events().get(j), want.events().get(j));
            }
        }

        var e = scenario.expectedError();
        if (e == null) {
            assertThat(gotError).isNull();
        } else if ("compacted".equals(e.type())) {
            assertThat(gotError).isInstanceOf(CompactedException.class);
            assertThat(((CompactedException) gotError).getCompactRevision()).isEqualTo(e.compactRevision());
        } else if ("canceled".equals(e.type())) {
            assertThat(gotError).isExactlyInstanceOf(WatchException.class);
            assertThat(((WatchException) gotError).getCancelReason()).isEqualTo(e.reason());
        } else {
            throw new AssertionError("unknown expected error type " + e.type());
        }

        assertThat(stub.creates).hasSize(scenario.expectedRequests().size());
        for (int i = 0; i < stub.creates.size(); i++) {
            var req = stub.creates.get(i);
            var want = scenario.expectedRequests().get(i);
            assertThat(req.getTable().toStringUtf8()).isEqualTo(scenario.table());
            assertThat(req.getKey().toStringUtf8()).isEqualTo(scenario.key());
            assertThat(req.getRangeEnd().toStringUtf8()).isEqualTo(want.rangeEnd());
            assertThat(req.getStartRevision()).isEqualTo(want.startRevision());
            assertThat(req.getPrevKv()).isEqualTo(want.prevKV());
            assertThat(req.getProgressNotify()).isEqualTo(want.progressNotify());
            assertThat(req.getFragment()).isEqualTo(want.fragment());
            assertThat(req.getFiltersList()).extracting(Enum::name).containsExactlyElementsOf(want.filters());
        }
    }

    private static void assertWatchEvent(WatchEvent got, WatchEventFixture want) {
        assertThat(got.type().name()).isEqualTo(want.type());
        assertWatchKv(got.kv(), want.kv());
        if (want.prevKv() == null) {
            assertThat(got.prevKv()).isNull();
        } else {
            assertWatchKv(got.prevKv(), want.prevKv());
        }
    }

    private static void assertWatchKv(io.armadakv.core.api.KeyValue got, WatchKvFixture want) {
        assertThat(got.key().toString()).isEqualTo(want.key());
        assertThat(got.value().toString()).isEqualTo(want.value() == null ? "" : want.value());
        assertThat(got.createRevision()).isEqualTo(want.createRevision());
        assertThat(got.modRevision()).isEqualTo(want.modRevision());
    }

    private static List<Mvcc.Event> watchEvents(List<WatchEventFixture> events) {
        if (events == null) {
            return List.of();
        }
        return events.stream().map(e -> {
            var event = Mvcc.Event.newBuilder()
                    .setType(Mvcc.Event.EventType.valueOf(e.type()))
                    .setKv(watchKv(e.kv()));
            if (e.prevKv() != null) {
                event.setPrevKv(watchKv(e.prevKv()));
            }
            return event.build();
        }).toList();
    }

    private static Mvcc.KeyValue watchKv(WatchKvFixture kv) {
        return Mvcc.KeyValue.newBuilder()
                .setKey(ByteString.copyFromUtf8(kv.key()))
                .setValue(ByteString.copyFromUtf8(kv.value() == null ? "" : kv.value()))
                .setCreateRevision(kv.createRevision())
                .setModRevision(kv.modRevision())
                .build();
    }

    private static ByteSequence bytes(String value) {
        return ByteSequence.fromUtf8String(value);
    }

    private static ResponseHeader header(long revision) {
        return ResponseHeader.newBuilder().setRevision(revision).build();
    }

    private static List<mvcc.v1.Mvcc.KeyValue> kvList(List<KvPair> kvs) {
        return kvs.stream().map(CoreConformanceTest::keyValue).toList();
    }

    private static mvcc.v1.Mvcc.KeyValue keyValue(KvPair kv) {
        return mvcc.v1.Mvcc.KeyValue.newBuilder()
                .setKey(ByteString.copyFromUtf8(kv.key()))
                .setValue(ByteString.copyFromUtf8(kv.value()))
                .build();
    }

    private static final class KVConformanceStub extends KVGrpc.KVImplBase {
        private RangeRequest lastRangeRequest;
        private RangeRequest lastIterateRangeRequest;
        private PutRequest lastPutRequest;
        private DeleteRangeRequest lastDeleteRangeRequest;
        private TxnRequest lastTxnRequest;
        private RangeResponse rangeResponse = RangeResponse.getDefaultInstance();
        private List<RangeResponse> iterateResponses = List.of();
        private RuntimeException rangeError;
        private armada.v1.PutResponse putResponse = armada.v1.PutResponse.getDefaultInstance();
        private armada.v1.DeleteRangeResponse deleteResponse = armada.v1.DeleteRangeResponse.getDefaultInstance();
        private armada.v1.TxnResponse txnResponse = armada.v1.TxnResponse.getDefaultInstance();

        @Override
        public void range(RangeRequest request, StreamObserver<RangeResponse> responseObserver) {
            this.lastRangeRequest = request;
            if (rangeError != null) {
                responseObserver.onError(rangeError);
                return;
            }
            responseObserver.onNext(rangeResponse);
            responseObserver.onCompleted();
        }

        @Override
        public void iterateRange(RangeRequest request, StreamObserver<RangeResponse> responseObserver) {
            this.lastIterateRangeRequest = request;
            for (RangeResponse response : iterateResponses) {
                responseObserver.onNext(response);
            }
            responseObserver.onCompleted();
        }

        @Override
        public void put(PutRequest request, StreamObserver<armada.v1.PutResponse> responseObserver) {
            this.lastPutRequest = request;
            responseObserver.onNext(putResponse);
            responseObserver.onCompleted();
        }

        @Override
        public void deleteRange(DeleteRangeRequest request, StreamObserver<armada.v1.DeleteRangeResponse> responseObserver) {
            this.lastDeleteRangeRequest = request;
            responseObserver.onNext(deleteResponse);
            responseObserver.onCompleted();
        }

        @Override
        public void txn(TxnRequest request, StreamObserver<armada.v1.TxnResponse> responseObserver) {
            this.lastTxnRequest = request;
            responseObserver.onNext(txnResponse);
            responseObserver.onCompleted();
        }
    }

    private static final class WatchConformanceStub extends WatchGrpc.WatchImplBase {
        private final List<WatchStreamFixture> streams;
        private final List<WatchCreateRequest> creates = new CopyOnWriteArrayList<>();

        WatchConformanceStub(List<WatchStreamFixture> streams) {
            this.streams = streams;
        }

        @Override
        public StreamObserver<WatchRequest> watch(StreamObserver<armada.v1.WatchResponse> responseObserver) {
            return new StreamObserver<>() {
                @Override
                public void onNext(WatchRequest value) {
                    if (!value.hasCreateRequest()) {
                        return;
                    }
                    int index = creates.size();
                    creates.add(value.getCreateRequest());
                    if (index >= streams.size()) {
                        responseObserver.onError(Status.INTERNAL.withDescription("unexpected stream").asRuntimeException());
                        return;
                    }
                    var stream = streams.get(index);
                    for (var r : stream.responses()) {
                        responseObserver.onNext(armada.v1.WatchResponse.newBuilder()
                                .setHeader(header(r.header() == null ? 0 : r.header().revision()))
                                .setWatchId(1)
                                .setCreated(r.created())
                                .setCanceled(r.canceled())
                                .setCompactRevision(r.compactRevision())
                                .setCancelReason(r.cancelReason() == null ? "" : r.cancelReason())
                                .setFragment(r.fragment())
                                .addAllEvents(watchEvents(r.events()))
                                .build());
                    }
                    if (stream.error() != null && !stream.error().isEmpty()) {
                        responseObserver.onError(Status.fromCode(Status.Code.valueOf(stream.error()))
                                .withDescription("conformance stream error").asRuntimeException());
                    }
                }

                @Override
                public void onError(Throwable t) {
                }

                @Override
                public void onCompleted() {
                }
            };
        }
    }

    private static final class ClusterConformanceStub extends ClusterGrpc.ClusterImplBase {
        private MemberListResponse response = MemberListResponse.getDefaultInstance();

        @Override
        public void memberList(MemberListRequest request, StreamObserver<MemberListResponse> responseObserver) {
            responseObserver.onNext(response);
            responseObserver.onCompleted();
        }
    }

    record CoreConformanceFixture(Scenarios scenarios) {
        static CoreConformanceFixture load() throws IOException {
            try (InputStream input = CoreConformanceTest.class.getClassLoader().getResourceAsStream("core-sdk.json")) {
                if (input == null) {
                    throw new IOException("missing core-sdk.json conformance fixture");
                }
                return JsonMapper.builder()
                        .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false)
                        .build()
                        .readValue(input, CoreConformanceFixture.class);
            }
        }
    }

    record Scenarios(
            RangeScenario getDefault,
            RangeScenario getPrefixKeysOnly,
            RangeScenario getCountOnlyRange,
            RangeScenario getRevisionFilters,
            IterateScenario iteratePrefix,
            IterateScenario iterateRevisionFilters,
            PutScenario putPrevKV,
            DeleteScenario deletePrefixPrevKV,
            DeleteScenario deleteRange,
            TxnScenario txnCompareAndOps,
            TxnScenario txnFailureOps,
            TxnTargetsScenario txnCompareTargets,
            RangeScenario txnGetRevisionFilters,
            ErrorScenario getUnavailableError,
            MemberListScenario memberList,
            WatchScenario watchOptions,
            WatchScenario watchFilters,
            WatchScenario watchFragments,
            WatchScenario watchProgressResume,
            WatchScenario watchResumeAfterEvents,
            WatchScenario watchResumeStartNow,
            WatchScenario watchCompacted,
            WatchScenario watchCreateCanceled
    ) {
    }

    record WatchScenario(String table, String key, WatchOptions options, List<WatchStreamFixture> streams,
                         List<WatchExpectedRequest> expectedRequests, List<WatchExpectedResponse> expectedResponses,
                         WatchExpectedError expectedError) {
    }

    record WatchOptions(String rangeEnd, boolean prefix, long startRevision, boolean prevKV, boolean progressNotify,
                        boolean filterPut, boolean filterDelete) {
    }

    record WatchStreamFixture(List<WatchResponseFixture> responses, String error) {
    }

    record WatchResponseFixture(HeaderFixture header, boolean created, boolean canceled, long compactRevision,
                                String cancelReason, boolean fragment, List<WatchEventFixture> events) {
    }

    record WatchEventFixture(String type, WatchKvFixture kv, WatchKvFixture prevKv) {
    }

    record WatchKvFixture(String key, String value, long createRevision, long modRevision) {
    }

    record WatchExpectedRequest(String rangeEnd, long startRevision, boolean prevKV, boolean progressNotify, boolean fragment,
                                List<String> filters) {
    }

    record WatchExpectedResponse(long revision, boolean progressNotify, List<WatchEventFixture> events) {
    }

    record WatchExpectedError(String type, long compactRevision, String reason) {
    }

    record RangeScenario(String table, String key, RangeOptions options, RangeExpectedRequest expectedRequest, RangeResponseFixture response) {
    }

    record IterateScenario(String table, String key, RangeOptions options, RangeExpectedRequest expectedRequest, List<RangeResponseFixture> responseChunks) {
    }

    record PutScenario(String table, String key, String value, PutOptions options, PutExpectedRequest expectedRequest, PutResponseFixture response) {
    }

    record DeleteScenario(String table, String key, DeleteOptions options, DeleteExpectedRequest expectedRequest, DeleteResponseFixture response) {
    }

    record TxnScenario(String table, TxnCompare compare, List<TxnOp> success, List<TxnOp> failure, TxnResponseFixture response) {
    }

    record MemberListScenario(String cluster, List<MemberFixture> members) {
    }

    record RangeOptions(String rangeEnd, boolean prefix, boolean serializable, boolean keysOnly, boolean countOnly, long limit,
                        long minModRevision, long maxModRevision, long minCreateRevision, long maxCreateRevision) {
    }

    record PutOptions(boolean prevKV) {
    }

    record DeleteOptions(String rangeEnd, boolean prefix, boolean prevKV) {
    }

    record RangeExpectedRequest(String rangeEnd, long limit, boolean linearizable, boolean keysOnly, boolean countOnly,
                                long minModRevision, long maxModRevision, long minCreateRevision, long maxCreateRevision) {
    }

    record PutExpectedRequest(boolean prevKV) {
    }

    record DeleteExpectedRequest(String rangeEnd, boolean prevKV) {
    }

    record HeaderFixture(long revision) {
    }

    record KvPair(String key, String value) {
    }

    record RangeResponseFixture(HeaderFixture header, List<KvPair> kvs, long count, boolean more) {
    }

    record PutResponseFixture(HeaderFixture header, KvPair prevKv) {
    }

    record DeleteResponseFixture(HeaderFixture header, long deleted, List<KvPair> prevKvs) {
    }

    record TxnCompare(String key, String value, String result) {
    }

    record TxnTargetsScenario(String table, List<TxnTargetCase> cases) {
    }

    record TxnTargetCase(String name, String key, String rangeEnd, boolean prefix, String target, String result,
                         String value, long revision, TxnTargetExpected expected) {
    }

    record TxnTargetExpected(String rangeEnd, String target, String result, String targetUnion, String value,
                             long revision) {
    }

    record TxnOp(String type, String key, String value, boolean prevKV) {
    }

    record TxnResponseFixture(HeaderFixture header, boolean succeeded, List<TxnResponseOp> responses) {
    }

    record TxnResponseOp(String type, KvPair prevKv, long deleted, List<KvPair> prevKvs) {
    }

    record MemberFixture(String id, String name, List<String> peerURLs, List<String> clientURLs) {
    }

    record ErrorScenario(String table, String key, String code) {
    }
}
