// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0
package main

import (
	"context"
	"testing"

	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
)

func TestBusinessMetricsUseOnlyFixedNamesAndNoAttributes(t *testing.T) {
	reader := sdkmetric.NewManualReader()
	provider := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader))
	metrics, err := newBusinessMetrics(provider.Meter("checkout-test"))
	if err != nil {
		t.Fatal(err)
	}

	ctx := context.Background()
	metrics.checkoutAttempts.Add(ctx, 1)
	metrics.checkoutSuccesses.Add(ctx, 1)
	metrics.emptyCartCheckouts.Add(ctx, 1)

	var result metricdata.ResourceMetrics
	if err := reader.Collect(ctx, &result); err != nil {
		t.Fatal(err)
	}
	want := map[string]bool{
		"app.checkout.attempts":   false,
		"app.checkout.success":    false,
		"app.empty_cart.checkout": false,
	}
	for _, scope := range result.ScopeMetrics {
		for _, measurement := range scope.Metrics {
			if _, ok := want[measurement.Name]; !ok {
				continue
			}
			want[measurement.Name] = true
			sum, ok := measurement.Data.(metricdata.Sum[int64])
			if !ok || len(sum.DataPoints) != 1 {
				t.Fatalf("%s did not export one integer counter", measurement.Name)
			}
			if sum.DataPoints[0].Attributes.Len() != 0 {
				t.Fatalf("%s unexpectedly exported metric labels", measurement.Name)
			}
		}
	}
	for name, found := range want {
		if !found {
			t.Errorf("metric %s was not exported", name)
		}
	}
}
