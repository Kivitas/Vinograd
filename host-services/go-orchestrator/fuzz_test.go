package main

import (
	"bytes"
	"testing"
)

func FuzzAggregate(f *testing.F) {
	f.Add([]byte(ExpectedHeader + "\n"))
	f.Fuzz(func(t *testing.T, data []byte) {
		_, _ = aggregateReader(bytes.NewReader(data))
	})
}
