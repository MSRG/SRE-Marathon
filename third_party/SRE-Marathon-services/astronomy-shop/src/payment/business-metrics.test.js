// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

const test = require('node:test');
const assert = require('node:assert/strict');
const { createPaymentMetrics } = require('./business-metrics');

test('payment metrics use fixed names without attributes', () => {
  const observations = [];
  const meter = {
    createCounter: name => ({
      add: (value, attributes) => observations.push({ name, value, attributes })
    })
  };

  const metrics = createPaymentMetrics(meter);
  metrics.recordAttempt();
  metrics.recordFailure();

  assert.deepEqual(new Set(observations.map(item => item.name)), new Set([
    'app.payment.attempts',
    'app.payment.failures'
  ]));
  assert.equal(observations.length, 4);
  assert.ok(observations.every(item => item.attributes === undefined));
});
