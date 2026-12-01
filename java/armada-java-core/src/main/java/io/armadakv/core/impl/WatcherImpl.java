/*
 * Copyright JAMF Software, LLC
 */

package io.armadakv.core.impl;

import armada.v1.WatchCreateRequest;
import armada.v1.WatchGrpc;
import armada.v1.WatchRequest;
import io.armadakv.core.CompactedException;
import io.armadakv.core.Errors;
import io.armadakv.core.RetryConfig;
import io.armadakv.core.Watch;
import io.armadakv.core.WatchException;
import io.armadakv.core.api.ByteSequence;
import io.armadakv.core.api.KeyValue;
import io.armadakv.core.api.Response;
import io.armadakv.core.api.WatchEvent;
import io.armadakv.core.api.WatchResponse;
import io.grpc.Status;
import io.grpc.stub.ClientCallStreamObserver;
import io.grpc.stub.ClientResponseObserver;
import mvcc.v1.Mvcc;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.NoSuchElementException;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

final class WatcherImpl implements Watch.Watcher {

    private static final Logger LOGGER = LoggerFactory.getLogger(WatcherImpl.class);
    private static final Object CLOSED = new Object();

    private final WatchGrpc.WatchStub stub;
    private final WatchCreateRequest request;
    private final RetryConfig retryConfig;
    private final BlockingQueue<Object> queue = new LinkedBlockingQueue<>();
    private final Object lock = new Object();
    private final List<Mvcc.Event> fragments = new ArrayList<>();

    private volatile boolean closed;
    // guarded by lock
    private Call call;

    // consumer state
    private long nextRevision;
    private int attempts;
    private boolean requested;
    private WatchResponse next;
    private RuntimeException failure;

    WatcherImpl(WatchGrpc.WatchStub stub, WatchCreateRequest request, long startRevision, RetryConfig retryConfig) {
        this.stub = stub;
        this.request = request;
        this.retryConfig = retryConfig;
        this.nextRevision = startRevision;
        start();
    }

    @Override
    public boolean hasNext() {
        if (closed) {
            return false;
        }
        if (failure != null) {
            throw failure;
        }
        try {
            while (next == null) {
                Call current = currentCall();
                if (current == null) {
                    current = open();
                    if (current == null) {
                        return false;
                    }
                }
                if (!requested) {
                    current.request();
                    requested = true;
                }
                Object item = queue.take();
                if (item == CLOSED) {
                    return false;
                }
                Signal signal = (Signal) item;
                if (signal.source != current) {
                    continue;
                }
                if (signal.response != null) {
                    requested = false;
                    process(signal.response);
                } else {
                    streamEnded(signal.error);
                }
            }
            return true;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            close();
            throw Status.CANCELLED.withDescription("interrupted").withCause(e).asRuntimeException();
        }
    }

    @Override
    public WatchResponse next() {
        if (!hasNext()) {
            throw new NoSuchElementException();
        }
        var response = next;
        next = null;
        return response;
    }

    @Override
    public void close() {
        if (closed) {
            return;
        }
        closed = true;
        synchronized (lock) {
            if (call != null) {
                call.cancel("watcher closed");
                call = null;
            }
        }
        queue.offer(CLOSED);
    }

    private Call currentCall() {
        synchronized (lock) {
            return call;
        }
    }

    private Call open() throws InterruptedException {
        if (attempts > 0 && !backoff()) {
            return null;
        }
        return start();
    }

    private Call start() {
        synchronized (lock) {
            if (closed) {
                return null;
            }
            fragments.clear();
            requested = true;
            call = new Call();
            stub.watch(call);
            call.send(WatchRequest.newBuilder()
                    .setCreateRequest(request.toBuilder().setStartRevision(nextRevision))
                    .build());
            return call;
        }
    }

    private boolean backoff() throws InterruptedException {
        long delay = Duration.of(retryConfig.delay(), retryConfig.unit()).toNanos() << Math.min(attempts - 1, 20);
        long deadline = System.nanoTime() + Math.min(delay, Duration.of(retryConfig.maxDelay(), retryConfig.unit()).toNanos());
        LOGGER.debug("resuming watch from revision {} (attempt: {})", nextRevision, attempts);
        for (long remaining = deadline - System.nanoTime(); remaining > 0; remaining = deadline - System.nanoTime()) {
            if (queue.poll(remaining, TimeUnit.NANOSECONDS) == CLOSED) {
                return false;
            }
        }
        return !closed;
    }

    private void streamEnded(Throwable error) {
        synchronized (lock) {
            call = null;
        }
        Status status = error == null ? Status.UNAVAILABLE.withDescription("stream ended") : Status.fromThrowable(error);
        if (!Errors.isRetryable(status)) {
            failure = status.asRuntimeException();
            throw failure;
        }
        LOGGER.debug("watch stream ended: {}", status);
        attempts++;
    }

    private void process(armada.v1.WatchResponse response) {
        if (response.getCanceled()) {
            failure = response.getCompactRevision() > 0
                    ? new CompactedException(response.getCancelReason(), response.getCompactRevision())
                    : new WatchException(response.getCancelReason());
            synchronized (lock) {
                if (call != null) {
                    call.cancel("watch canceled by server");
                    call = null;
                }
            }
            throw failure;
        }
        if (response.getCreated()) {
            attempts = 0;
            if (nextRevision == 0) {
                nextRevision = response.getHeader().getRevision() + 1;
            }
            return;
        }
        if (response.getFragment()) {
            fragments.addAll(response.getEventsList());
            return;
        }
        var header = new Response.HeaderImpl(response.getHeader());
        if (response.getEventsCount() == 0 && fragments.isEmpty()) {
            nextRevision = Math.max(nextRevision, response.getHeader().getRevision() + 1);
            next = new WatchResponse(header, List.of());
            return;
        }
        fragments.addAll(response.getEventsList());
        var events = new ArrayList<WatchEvent>(fragments.size());
        for (var event : fragments) {
            // drop anything already delivered before a resume
            if (event.getKv().getModRevision() >= nextRevision) {
                events.add(toEvent(event));
            }
        }
        fragments.clear();
        if (events.isEmpty()) {
            return;
        }
        nextRevision = events.get(events.size() - 1).kv().modRevision() + 1;
        next = new WatchResponse(header, List.copyOf(events));
    }

    private static WatchEvent toEvent(Mvcc.Event event) {
        var type = event.getType() == Mvcc.Event.EventType.DELETE ? WatchEvent.EventType.DELETE : WatchEvent.EventType.PUT;
        return new WatchEvent(type, toKeyValue(event.getKv()), event.hasPrevKv() ? toKeyValue(event.getPrevKv()) : null);
    }

    private static KeyValue toKeyValue(Mvcc.KeyValue kv) {
        return new KeyValue(ByteSequence.from(kv.getKey()), ByteSequence.from(kv.getValue()), kv.getCreateRevision(), kv.getModRevision());
    }

    private record Signal(Call source, armada.v1.WatchResponse response, Throwable error) {
    }

    private final class Call implements ClientResponseObserver<WatchRequest, armada.v1.WatchResponse> {

        // guarded by lock
        private ClientCallStreamObserver<WatchRequest> requestStream;

        @Override
        public void beforeStart(ClientCallStreamObserver<WatchRequest> requestStream) {
            this.requestStream = requestStream;
            requestStream.disableAutoRequestWithInitial(1);
        }

        void send(WatchRequest request) {
            requestStream.onNext(request);
        }

        void request() {
            synchronized (lock) {
                requestStream.request(1);
            }
        }

        void cancel(String message) {
            requestStream.cancel(message, null);
        }

        @Override
        public void onNext(armada.v1.WatchResponse value) {
            queue.add(new Signal(this, value, null));
        }

        @Override
        public void onError(Throwable t) {
            queue.add(new Signal(this, null, t));
        }

        @Override
        public void onCompleted() {
            queue.add(new Signal(this, null, null));
        }
    }
}
