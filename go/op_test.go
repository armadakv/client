// Copyright Armada Contributors

package client

import (
	"testing"

	armadapb "github.com/armadakv/client/go/internal/proto"
	"google.golang.org/protobuf/proto"
)

func TestCompareRequestBuilding(t *testing.T) {
	tests := []struct {
		name string
		cmp  Cmp
		want *armadapb.Compare
	}{
		{
			name: "value equal",
			cmp:  Compare(Value("k"), "=", "v"),
			want: &armadapb.Compare{
				Key:         []byte("k"),
				Target:      armadapb.Compare_VALUE,
				Result:      armadapb.Compare_EQUAL,
				TargetUnion: &armadapb.Compare_Value{Value: []byte("v")},
			},
		},
		{
			name: "value existence check",
			cmp:  Value("k"),
			want: &armadapb.Compare{Key: []byte("k"), Target: armadapb.Compare_VALUE},
		},
		{
			name: "value existence check over prefix",
			cmp:  Value("pref/").WithPrefix(),
			want: &armadapb.Compare{Key: []byte("pref/"), RangeEnd: []byte("pref0"), Target: armadapb.Compare_VALUE},
		},
		{
			name: "create revision absent",
			cmp:  Compare(CreateRevision("k"), "=", 0),
			want: &armadapb.Compare{
				Key:         []byte("k"),
				Target:      armadapb.Compare_CREATE,
				Result:      armadapb.Compare_EQUAL,
				TargetUnion: &armadapb.Compare_CreateRevision{CreateRevision: 0},
			},
		},
		{
			name: "create revision exists",
			cmp:  Compare(CreateRevision("k"), ">", int64(0)),
			want: &armadapb.Compare{
				Key:         []byte("k"),
				Target:      armadapb.Compare_CREATE,
				Result:      armadapb.Compare_GREATER,
				TargetUnion: &armadapb.Compare_CreateRevision{CreateRevision: 0},
			},
		},
		{
			name: "mod revision equal",
			cmp:  Compare(ModRevision("k"), "=", int64(42)),
			want: &armadapb.Compare{
				Key:         []byte("k"),
				Target:      armadapb.Compare_MOD,
				Result:      armadapb.Compare_EQUAL,
				TargetUnion: &armadapb.Compare_ModRevision{ModRevision: 42},
			},
		},
		{
			name: "mod revision not equal int",
			cmp:  Compare(ModRevision("k"), "!=", 7),
			want: &armadapb.Compare{
				Key:         []byte("k"),
				Target:      armadapb.Compare_MOD,
				Result:      armadapb.Compare_NOT_EQUAL,
				TargetUnion: &armadapb.Compare_ModRevision{ModRevision: 7},
			},
		},
		{
			name: "mod revision less over range",
			cmp:  Compare(ModRevision("a"), "<", int64(10)).WithRange("c"),
			want: &armadapb.Compare{
				Key:         []byte("a"),
				RangeEnd:    []byte("c"),
				Target:      armadapb.Compare_MOD,
				Result:      armadapb.Compare_LESS,
				TargetUnion: &armadapb.Compare_ModRevision{ModRevision: 10},
			},
		},
		{
			name: "create revision over prefix",
			cmp:  Compare(CreateRevision("pref/").WithPrefix(), "<", int64(5)),
			want: &armadapb.Compare{
				Key:         []byte("pref/"),
				RangeEnd:    []byte("pref0"),
				Target:      armadapb.Compare_CREATE,
				Result:      armadapb.Compare_LESS,
				TargetUnion: &armadapb.Compare_CreateRevision{CreateRevision: 5},
			},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			txn := OpTxn([]Cmp{tt.cmp}, nil, nil)
			req := txn.toTxnRequest("table")
			if len(req.Compare) != 1 {
				t.Fatalf("unexpected compare count: %d", len(req.Compare))
			}
			if !proto.Equal(req.Compare[0], tt.want) {
				t.Fatalf("unexpected compare:\n got %v\nwant %v", req.Compare[0], tt.want)
			}
		})
	}
}

func TestComparePanics(t *testing.T) {
	tests := []struct {
		name string
		fn   func()
	}{
		{"unknown operator", func() { Compare(ModRevision("k"), ">=", int64(1)) }},
		{"revision operand string", func() { Compare(ModRevision("k"), "=", "1") }},
		{"revision operand uint64", func() { Compare(CreateRevision("k"), "=", uint64(1)) }},
		{"value operand int", func() { Compare(Value("k"), "=", 1) }},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			defer func() {
				if recover() == nil {
					t.Fatal("expected panic")
				}
			}()
			tt.fn()
		})
	}
}
