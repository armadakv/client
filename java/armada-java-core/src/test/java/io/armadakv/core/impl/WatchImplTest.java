/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import armada.v1.ResponseHeader;
import armada.v1.WatchCreateRequest;
import armada.v1.WatchGrpc;
import armada.v1.WatchRequest;
import com.google.protobuf.ByteString;
import io.armadakv.core.CompactedException;
import io.armadakv.core.RetryConfig;
import io.armadakv.core.Watch;
import io.armadakv.core.WatchException;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.WatchEvent;
import io.armadakv.core.api.WatchResponse;
import io.armadakv.core.options.WatchOption;
import io.armadakv.test.GrpcServerExtension;
import io.grpc.CallOptions;
import io.grpc.Channel;
import io.grpc.ClientCall;
import io.grpc.ClientInterceptor;
import io.grpc.ClientInterceptors;
import io.grpc.ForwardingClientCall;
import io.grpc.MethodDescriptor;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.ServerCallStreamObserver;
import io.grpc.stub.StreamObserver;
import mvcc.v1.Mvcc;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.extension.RegisterExtension;

import java.util.List;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BiConsumer;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

@Timeout(10)
class WatchImplTest {

    private static final ByteSequence TABLE = ByteSequence.fromUtf8String("table");
    private static final ByteSequence KEY = ByteSequence.fromUtf8String("key");

    @RegisterExtension
    final GrpcServerExtension server = new GrpcServerExtension();

    private final AtomicInteger requested = new AtomicInteger();
    private FakeWatchService service;
    private WatchImpl client;

    @BeforeEach
    void setUp() {
        service = new FakeWatchService();
        server.getServiceRegistry().addService(service);
        Channel channel = ClientInterceptors.intercept(server.getChannel(), new RequestCounter());
        client = new WatchImpl(channel, RetryConfig.NO_RETRY);
    }

    @Test
    void createRequestMapping() {
        var req = WatchImpl.createRequest(TABLE, KEY, WatchOption.builder()
                .withStartRevision(42)
                .withPrevKV()
                .withNoPut()
                .withNoDelete()
                .withProgressNotify()
                .build());
        assertThat(req.getTable()).isEqualTo(ByteString.copyFromUtf8("table"));
        assertThat(req.getKey()).isEqualTo(ByteString.copyFromUtf8("key"));
        assertThat(req.getRangeEnd()).isEmpty();
        assertThat(req.getStartRevision()).isEqualTo(42);
        assertThat(req.getPrevKv()).isTrue();
        assertThat(req.getProgressNotify()).isTrue();
        assertThat(req.getFragment()).isTrue();
        assertThat(req.getFiltersList()).containsExactly(WatchCreateRequest.FilterType.NOPUT, WatchCreateRequest.FilterType.NODELETE);

        var def = WatchImpl.createRequest(TABLE, KEY, WatchOption.DEFAULT);
        assertThat(def.getStartRevision()).isZero();
        assertThat(def.getPrevKv()).isFalse();
        assertThat(def.getProgressNotify()).isFalse();
        assertThat(def.getFiltersList()).isEmpty();
        assertThat(def.getFragment()).isTrue();

        var prefix = WatchImpl.createRequest(TABLE, KEY, WatchOption.builder().isPrefix(true).build());
        assertThat(prefix.getRangeEnd()).isEqualTo(ByteString.copyFromUtf8("kez"));

        var range = WatchImpl.createRequest(TABLE, KEY, WatchOption.builder().withRange(ByteSequence.fromUtf8String("z")).build());
        assertThat(range.getRangeEnd()).isEqualTo(ByteString.copyFromUtf8("z"));

        var all = WatchImpl.createRequest(TABLE, KEY, WatchOption.builder().isAll(true).build());
        assertThat(all.getKey()).isEmpty();
        assertThat(all.getRangeEnd()).isEqualTo(ByteString.copyFrom(new byte[]{0}));
    }

    @Test
    void sendsCreateRequestAndSkipsCreatedAck() {
        service.script((create, stream) -> {
            stream.send(created(10));
            stream.send(events(11, put("a", 11)));
        });

        try (var watcher = client.watch(TABLE, KEY, WatchOption.builder().withPrevKV().build())) {
            var response = watcher.next();
            assertThat(response.isProgressNotify()).isFalse();
            assertThat(response.header().getRevision()).isEqualTo(11);
            assertThat(response.events()).singleElement().satisfies(e -> {
                assertThat(e.type()).isEqualTo(WatchEvent.EventType.PUT);
                assertThat(e.kv().key().toString()).isEqualTo("a");
                assertThat(e.kv().modRevision()).isEqualTo(11);
                assertThat(e.kv().createRevision()).isEqualTo(1);
                assertThat(e.prevKv()).isNull();
            });
        }
        assertThat(service.creates).singleElement().satisfies(c -> {
            assertThat(c.getKey()).isEqualTo(ByteString.copyFromUtf8("key"));
            assertThat(c.getPrevKv()).isTrue();
            assertThat(c.getFragment()).isTrue();
        });
    }

    @Test
    void reassemblesFragments() {
        service.script((create, stream) -> {
            stream.send(created(4));
            stream.send(events(5, put("a", 5), put("b", 5)).toBuilder().setFragment(true).build());
            stream.send(events(5, put("c", 5)).toBuilder().setFragment(true).build());
            stream.send(events(5, delete("d", 5)));
            stream.send(events(6, put("e", 6)));
        });

        try (var watcher = client.watch(TABLE, KEY)) {
            var first = watcher.next();
            assertThat(first.events()).extracting(e -> e.kv().key().toString()).containsExactly("a", "b", "c", "d");
            assertThat(first.events().get(3).type()).isEqualTo(WatchEvent.EventType.DELETE);
            assertThat(keys(watcher.next())).containsExactly("e");
        }
    }

    @Test
    void progressNotification() {
        service.script((create, stream) -> {
            stream.send(created(10));
            stream.send(events(20));
            stream.send(events(21, put("a", 21)));
        });

        try (var watcher = client.watch(TABLE, KEY, WatchOption.builder().withProgressNotify().build())) {
            var progress = watcher.next();
            assertThat(progress.isProgressNotify()).isTrue();
            assertThat(progress.header().getRevision()).isEqualTo(20);
            assertThat(watcher.next().isProgressNotify()).isFalse();
        }
        assertThat(service.creates.get(0).getProgressNotify()).isTrue();
    }

    @Test
    void resumesAfterEventsWithoutDuplicates() {
        service.script((create, stream) -> {
            stream.send(created(10));
            stream.send(events(11, put("a", 11)));
            stream.send(events(12, put("b", 12)));
            stream.send(events(13, put("c", 13)).toBuilder().setFragment(true).build());
            stream.fail(Status.UNAVAILABLE);
        }, (create, stream) -> {
            stream.send(created(15));
            stream.send(events(12, put("b", 12)));
            stream.send(events(13, put("c", 13), put("d", 13)));
            stream.send(events(14, put("e", 14)));
        });

        try (var watcher = client.watch(TABLE, KEY)) {
            assertThat(keys(watcher.next())).containsExactly("a");
            assertThat(keys(watcher.next())).containsExactly("b");
            assertThat(keys(watcher.next())).containsExactly("c", "d");
            assertThat(keys(watcher.next())).containsExactly("e");
        }
        assertThat(service.creates).extracting(WatchCreateRequest::getStartRevision).containsExactly(0L, 13L);
    }

    @Test
    void resumesAfterProgress() {
        service.script((create, stream) -> {
            stream.send(created(10));
            stream.send(events(11, put("a", 11)));
            stream.send(events(30));
            stream.fail(Status.UNAVAILABLE);
        }, (create, stream) -> {
            stream.send(created(31));
            stream.send(events(31, put("b", 31)));
        });

        try (var watcher = client.watch(TABLE, KEY, WatchOption.builder().withStartRevision(5).build())) {
            assertThat(keys(watcher.next())).containsExactly("a");
            assertThat(watcher.next().isProgressNotify()).isTrue();
            assertThat(keys(watcher.next())).containsExactly("b");
        }
        assertThat(service.creates).extracting(WatchCreateRequest::getStartRevision).containsExactly(5L, 31L);
    }

    @Test
    void resumesStartNowWatchAfterCreatedRevision() {
        service.script((create, stream) -> {
            stream.send(created(7));
            stream.fail(Status.UNAVAILABLE);
        }, (create, stream) -> stream.fail(Status.UNAVAILABLE.withDescription("connection lost")), (create, stream) -> {
            stream.send(created(9));
            stream.send(events(8, put("a", 8)));
        });

        try (var watcher = client.watch(TABLE, KEY)) {
            assertThat(keys(watcher.next())).containsExactly("a");
        }
        assertThat(service.creates).extracting(WatchCreateRequest::getStartRevision).containsExactly(0L, 8L, 8L);
    }

    @Test
    void compactedCancellation() {
        service.script((create, stream) -> stream.send(created(10).toBuilder()
                .setCanceled(true)
                .setCompactRevision(3)
                .setCancelReason("compacted")
                .build()));

        try (var watcher = client.watch(TABLE, KEY, WatchOption.builder().withStartRevision(1).build())) {
            var thrown = catchThrowable(watcher::hasNext);
            assertThat(thrown).isInstanceOf(CompactedException.class);
            assertThat(((CompactedException) thrown).getCompactRevision()).isEqualTo(3);
            assertThat(catchThrowable(watcher::next)).isSameAs(thrown);
        }
        assertThat(service.streams.get(0).awaitCancel()).isTrue();
    }

    @Test
    void createRejection() {
        service.script((create, stream) -> stream.send(created(0).toBuilder()
                .setCanceled(true)
                .setCancelReason("table must be set")
                .build()));

        try (var watcher = client.watch(TABLE, KEY)) {
            var thrown = catchThrowable(watcher::next);
            assertThat(thrown).isExactlyInstanceOf(WatchException.class);
            assertThat(((WatchException) thrown).getCancelReason()).isEqualTo("table must be set");
        }
    }

    @Test
    void serverCancelAfterEvents() {
        service.script((create, stream) -> {
            stream.send(created(10));
            stream.send(events(11, put("a", 11)));
            stream.send(armada.v1.WatchResponse.newBuilder().setHeader(header(12)).setCanceled(true).setCancelReason("table deleted").build());
        });

        try (var watcher = client.watch(TABLE, KEY)) {
            assertThat(keys(watcher.next())).containsExactly("a");
            assertThat(catchThrowable(watcher::hasNext)).isExactlyInstanceOf(WatchException.class);
        }
    }

    @Test
    void nonRetryableErrorIsThrown() {
        service.script((create, stream) -> stream.fail(Status.PERMISSION_DENIED));

        try (var watcher = client.watch(TABLE, KEY)) {
            var thrown = catchThrowable(watcher::hasNext);
            assertThat(thrown).isInstanceOf(StatusRuntimeException.class);
            assertThat(Status.fromThrowable(thrown).getCode()).isEqualTo(Status.Code.PERMISSION_DENIED);
        }
        assertThat(service.creates).hasSize(1);
    }

    @Test
    void closeCancelsCall() throws Exception {
        service.script((create, stream) -> stream.send(created(10)));

        var watcher = client.watch(TABLE, KEY);
        var result = new AtomicReference<Boolean>();
        var consumer = new Thread(() -> result.set(watcher.hasNext()));
        consumer.start();

        var stream = service.awaitStream(0);
        stream.awaitCreated();
        watcher.close();
        consumer.join(5000);

        assertThat(result.get()).isFalse();
        assertThat(stream.awaitCancel()).isTrue();
        assertThat(watcher.hasNext()).isFalse();
    }

    @Test
    void closingWatchClientClosesWatchersAndRejectsNewOnes() throws Exception {
        service.script((create, stream) -> stream.send(created(10)));

        var watcher = client.watch(TABLE, KEY);
        var result = new AtomicReference<Boolean>();
        var consumer = new Thread(() -> result.set(watcher.hasNext()));
        consumer.start();

        var stream = service.awaitStream(0);
        stream.awaitCreated();
        client.close();
        consumer.join(5000);

        assertThat(result.get()).isFalse();
        assertThat(stream.awaitCancel()).isTrue();
        assertThat(catchThrowable(() -> client.watch(TABLE, KEY))).isInstanceOf(IllegalStateException.class);
        assertThat(service.creates).hasSize(1);
    }

    @Test
    void closingClientClosesWatchers() throws Exception {
        service.script((create, stream) -> stream.send(created(10)));

        var owner = new ClientImpl(server.getChannel(), RetryConfig.NO_RETRY);
        var watcher = owner.getWatchClient().watch(TABLE, KEY);
        var stream = service.awaitStream(0);
        stream.awaitCreated();
        owner.close();

        assertThat(stream.awaitCancel()).isTrue();
        assertThat(watcher.hasNext()).isFalse();
    }

    @Test
    void interruptCancelsCall() throws Exception {
        service.script((create, stream) -> stream.send(created(10)));

        var watcher = client.watch(TABLE, KEY);
        var thrown = new AtomicReference<Throwable>();
        var interrupted = new AtomicBoolean();
        var consumer = new Thread(() -> {
            thrown.set(catchThrowable(watcher::hasNext));
            interrupted.set(Thread.currentThread().isInterrupted());
        });
        consumer.start();

        var stream = service.awaitStream(0);
        stream.awaitCreated();
        consumer.interrupt();
        consumer.join(5000);

        assertThat(Status.fromThrowable(thrown.get()).getCode()).isEqualTo(Status.Code.CANCELLED);
        assertThat(interrupted).isTrue();
        assertThat(stream.awaitCancel()).isTrue();
    }

    @Test
    void requestsOnlyWhatIsConsumed() throws Exception {
        service.script((create, stream) -> {
            stream.send(created(0));
            for (int i = 1; i <= 100; i++) {
                stream.send(events(i, put("k" + i, i)));
            }
        });

        try (var watcher = client.watch(TABLE, KEY)) {
            for (int i = 1; i <= 3; i++) {
                assertThat(keys(watcher.next())).containsExactly("k" + i);
            }
            Thread.sleep(100);
            // created ack + 3 events
            assertThat(requested.get()).isEqualTo(4);
        }
    }

    @Test
    void streamClosesWatcher() {
        service.script((create, stream) -> {
            stream.send(created(0));
            stream.send(events(1, put("a", 1)));
            stream.send(events(2, put("b", 2)));
        });

        try (var responses = client.watch(TABLE, KEY).stream()) {
            assertThat(responses.limit(2).map(WatchImplTest::keys)).containsExactly(List.of("a"), List.of("b"));
        }
        assertThat(service.streams.get(0).awaitCancel()).isTrue();
    }

    private static List<String> keys(WatchResponse response) {
        return response.events().stream().map(e -> e.kv().key().toString()).toList();
    }

    private static ResponseHeader header(long revision) {
        return ResponseHeader.newBuilder().setRevision(revision).build();
    }

    private static armada.v1.WatchResponse created(long revision) {
        return armada.v1.WatchResponse.newBuilder().setHeader(header(revision)).setWatchId(1).setCreated(true).build();
    }

    private static armada.v1.WatchResponse events(long revision, Mvcc.Event... events) {
        return armada.v1.WatchResponse.newBuilder().setHeader(header(revision)).setWatchId(1).addAllEvents(List.of(events)).build();
    }

    private static Mvcc.Event put(String key, long revision) {
        return Mvcc.Event.newBuilder()
                .setType(Mvcc.Event.EventType.PUT)
                .setKv(Mvcc.KeyValue.newBuilder().setKey(ByteString.copyFromUtf8(key)).setValue(ByteString.copyFromUtf8("v")).setCreateRevision(1).setModRevision(revision))
                .build();
    }

    private static Mvcc.Event delete(String key, long revision) {
        return Mvcc.Event.newBuilder()
                .setType(Mvcc.Event.EventType.DELETE)
                .setKv(Mvcc.KeyValue.newBuilder().setKey(ByteString.copyFromUtf8(key)).setCreateRevision(1).setModRevision(revision))
                .build();
    }

    private final class RequestCounter implements ClientInterceptor {
        @Override
        public <Q, R> ClientCall<Q, R> interceptCall(MethodDescriptor<Q, R> method, CallOptions callOptions, Channel next) {
            return new ForwardingClientCall.SimpleForwardingClientCall<>(next.newCall(method, callOptions)) {
                @Override
                public void request(int numMessages) {
                    requested.addAndGet(numMessages);
                    super.request(numMessages);
                }
            };
        }
    }

    private static final class FakeWatchService extends WatchGrpc.WatchImplBase {
        private final List<BiConsumer<WatchCreateRequest, FakeStream>> scripts = new CopyOnWriteArrayList<>();
        private final List<WatchCreateRequest> creates = new CopyOnWriteArrayList<>();
        private final List<FakeStream> streams = new CopyOnWriteArrayList<>();
        private final BlockingQueue<FakeStream> opened = new LinkedBlockingQueue<>();

        @SafeVarargs
        final void script(BiConsumer<WatchCreateRequest, FakeStream>... perStream) {
            scripts.addAll(List.of(perStream));
        }

        FakeStream awaitStream(int index) throws InterruptedException {
            while (streams.size() <= index) {
                opened.poll(5, TimeUnit.SECONDS);
            }
            return streams.get(index);
        }

        @Override
        public StreamObserver<WatchRequest> watch(StreamObserver<armada.v1.WatchResponse> responseObserver) {
            var stream = new FakeStream((ServerCallStreamObserver<armada.v1.WatchResponse>) responseObserver);
            var index = streams.size();
            streams.add(stream);
            opened.add(stream);
            return new StreamObserver<>() {
                @Override
                public void onNext(WatchRequest value) {
                    if (value.hasCreateRequest()) {
                        creates.add(value.getCreateRequest());
                        stream.created.countDown();
                        if (index < scripts.size()) {
                            scripts.get(index).accept(value.getCreateRequest(), stream);
                        }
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

    private static final class FakeStream {
        private final ServerCallStreamObserver<armada.v1.WatchResponse> observer;
        private final CountDownLatch created = new CountDownLatch(1);
        private final CountDownLatch cancelled = new CountDownLatch(1);

        FakeStream(ServerCallStreamObserver<armada.v1.WatchResponse> observer) {
            this.observer = observer;
            observer.setOnCancelHandler(cancelled::countDown);
        }

        void send(armada.v1.WatchResponse response) {
            observer.onNext(response);
        }

        void fail(Status status) {
            observer.onError(status.asRuntimeException());
        }

        void awaitCreated() throws InterruptedException {
            assertThat(created.await(5, TimeUnit.SECONDS)).isTrue();
        }

        boolean awaitCancel() {
            try {
                return cancelled.await(5, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return false;
            }
        }
    }
}
