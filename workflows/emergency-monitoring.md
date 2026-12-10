# Emergency handling

Triggers (engine): last-day spend ≥ +50% vs 7-day average, results ≤ −60% vs average,
`tracking_healthy: false`, any connector error, 7-day spend above `max_weekly_spend`.
Effect: incident recorded; scaling and promotions blocked; connector errors stop all writes for
that account this run; report marked URGENT. Emergency pausing is NOT automatic — it requires an
explicitly approved emergency policy. Anyone may turn the kill switch on:
`amb kill-switch on` (global) or `amb kill-switch on --account <key>`.
