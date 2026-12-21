// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

module.exports.createPaymentMetrics = meter => {
  const attempts = meter.createCounter('app.payment.attempts', {
    description: 'Number of payment attempts.'
  });
  const failures = meter.createCounter('app.payment.failures', {
    description: 'Number of failed payment attempts.'
  });

  // Establish both unlabeled time series even when the healthy baseline has no failures.
  attempts.add(0);
  failures.add(0);

  return {
    recordAttempt: () => attempts.add(1),
    recordFailure: () => failures.add(1)
  };
};
