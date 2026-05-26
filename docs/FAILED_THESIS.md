# Failed Thesis

This project started from a simple question:

Can Bitcoin network traffic act as an early warning signal for price regime
changes?

The working idea was that unusual peer traffic, bandwidth spikes, or other
transport-layer anomalies might reflect stress, capital flight, panic, or
speculative bursts before that pressure was fully visible in price.

The project was built to test that idea end to end:

- collect peer traffic and topology data from a real node
- enrich the network view with geography and ASN metadata
- store cycle-by-cycle snapshots
- generate anomaly features from bandwidth deltas
- test whether those anomalies lined up with short-horizon BTC direction
- optionally route the signal into paper trading or live execution

## What did not work well

- raw bandwidth was too noisy to stand alone as a trading signal
- the signal was confounded by node-specific conditions such as uptime, peer
  set, sync state, and local topology
- interesting anomalies did not consistently translate into a robust edge
- the measurement side became more convincing than the prediction side

## Why publish it

Negative results are still useful when the implementation is available.

This code may still help someone who wants to:

- test a different target variable
- use a different feature set
- run event studies on peer churn, mempool changes, or ASN concentration
- reuse the collector, storage, and dashboard components without the trading
  thesis

## Likely better follow-up directions

- peer churn instead of raw byte totals
- address propagation behavior
- mempool transitions and fee pressure
- geographic redistribution under major news events
- event-study analysis instead of direct directional prediction
