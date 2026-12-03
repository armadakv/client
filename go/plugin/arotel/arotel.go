// Copyright JAMF Software, LLC

package arotel

import (
	"context"
	"errors"
	"fmt"
	"unicode/utf8"

	client "github.com/armadakv/client/go"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	semconv "go.opentelemetry.io/otel/semconv/v1.21.0"
	"go.opentelemetry.io/otel/trace"
)

const instrumentationName = "github.com/armadakv/client/go/plugin/arotel"

// NewTracing returns a new Tracing that adds opentelemetry tracing to the client.
func NewTracing(opts ...Opt) *Tracing {
	t := &Tracing{}
	for _, opt := range opts {
		opt.apply(t)
	}
	if t.tracerProvider == nil {
		t.tracerProvider = otel.GetTracerProvider()
	}
	t.tracer = t.tracerProvider.Tracer(
		instrumentationName,
		trace.WithInstrumentationVersion(semVersion()),
		trace.WithSchemaURL(semconv.SchemaURL),
	)
	return t
}

var (
	_ client.HookKVOpDo = (*Tracing)(nil)
	_ client.HookWatch  = (*Tracing)(nil)
)

type Tracing struct {
	tracerProvider trace.TracerProvider
	tracer         trace.Tracer
	keyFormatter   func([]byte) (string, error)
}

func (t *Tracing) OnKVCall(ctx context.Context, table string, op client.Op, fn client.KvDo) (client.OpResponse, error) {
	// Set up the span options.
	attrs := []attribute.KeyValue{
		semconv.DBSystemKey.String("armada"),
		semconv.DBName(table),
	}
	spanName, attrs := t.opAttrs(attrs, op)
	opts := []trace.SpanStartOption{
		trace.WithAttributes(attrs...),
		trace.WithSpanKind(trace.SpanKindClient),
	}

	ctx, span := t.tracer.Start(ctx, spanName, opts...)
	defer span.End()

	response, err := fn(ctx, table, op)
	if err != nil {
		span.RecordError(err)
		span.SetStatus(codes.Error, err.Error())
	}
	return response, err
}

// OnWatch traces a watch as one span that ends when the caller stops iterating.
func (t *Tracing) OnWatch(ctx context.Context, table, key string, opts []client.OpOption, watch client.WatchDo) client.WatchIterator {
	return func(yield func(*client.WatchResponse, error) bool) {
		ctx, span := t.tracer.Start(ctx, "armada/watch",
			trace.WithSpanKind(trace.SpanKindClient),
			trace.WithAttributes(
				semconv.DBSystemKey.String("armada"),
				semconv.DBName(table),
				semconv.DBOperation("watch"),
				semconv.DBStatement(fmt.Sprintf("Watch/Watch key: %s", t.formatKey([]byte(key)))),
			),
		)
		var responses, events int
		var revision uint64
		defer func() {
			span.SetAttributes(
				attribute.Int("armada.watch.responses", responses),
				attribute.Int("armada.watch.events", events),
				attribute.Int64("armada.watch.revision", int64(revision)), //nolint:gosec
			)
			span.End()
		}()
		for resp, err := range watch(ctx, table, key, opts...) {
			switch {
			case err == nil:
				responses++
				events += len(resp.Events)
				if resp.Header != nil {
					revision = resp.Header.Revision
				}
			case !errors.Is(err, context.Canceled) && !errors.Is(err, context.DeadlineExceeded):
				span.RecordError(err)
				span.SetStatus(codes.Error, err.Error())
			}
			if !yield(resp, err) {
				return
			}
		}
	}
}

func (t *Tracing) opAttrs(attrs []attribute.KeyValue, op client.Op) (string, []attribute.KeyValue) {
	switch {
	case op.IsGet():
		attrs = append(attrs, semconv.DBOperation("get"))
		attrs = append(attrs, semconv.DBStatement(fmt.Sprintf("KV/Range key: %s rangeEnd: %s", t.formatKey(op.KeyBytes()), t.formatKey(op.RangeBytes()))))
		return "armada/get", attrs
	case op.IsIterate():
		attrs = append(attrs, semconv.DBOperation("iterate"))
		attrs = append(attrs, semconv.DBStatement(fmt.Sprintf("KV/IterateRange key: %s rangeEnd: %s", t.formatKey(op.KeyBytes()), t.formatKey(op.RangeBytes()))))
		return "armada/iterate", attrs
	case op.IsPut():
		attrs = append(attrs, semconv.DBOperation("put"))
		attrs = append(attrs, semconv.DBStatement(fmt.Sprintf("KV/Put key: %s", t.formatKey(op.KeyBytes()))))
		return "armada/put", attrs
	case op.IsDelete():
		attrs = append(attrs, semconv.DBOperation("delete"))
		attrs = append(attrs, semconv.DBStatement(fmt.Sprintf("KV/DeleteRange key: %s rangeEnd: %s", t.formatKey(op.KeyBytes()), t.formatKey(op.RangeBytes()))))
		return "armada/delete", attrs
	case op.IsTxn():
		attrs = append(attrs, semconv.DBOperation("txn"))
		attrs = append(attrs, semconv.DBStatement("KV/Txn ops"))
		return "armada/txn", attrs
	}
	return "armada/unknown", attrs
}

func (t *Tracing) formatKey(bytes []byte) string {
	if bytes == nil {
		return ""
	}
	var keykey string
	if t.keyFormatter != nil {
		k, err := t.keyFormatter(bytes)
		if err != nil || !utf8.ValidString(k) {
			return ""
		}
		keykey = k
	} else {
		if !utf8.Valid(bytes) {
			return ""
		}
		keykey = string(bytes)
	}
	return keykey
}
