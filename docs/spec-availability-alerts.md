# Spec: availability alerts

A watch tells a driver that a compatible connector showed free. Keep the message
time-specific and re-read current station facts when the notification opens.
A watch neither reserves a bay nor predicts availability on arrival.

## Delivery

Use visible APNs alerts. Ask for notification permission after the driver first
chooses Watch. Explain denied permission and keep the rest of the app usable.
Keep one alert per watch and reuse existing upstream cache and request budgets
regardless of the number of watches.

Store the charger's coordinates for lookup. Keep driver location, account and
vehicle data out of the watch store.

## Owner prerequisites

1. Approve activation and configure the Push Notifications capability and
   provisioning profile with `aps-environment`.
2. Provide an APNs signing key, key ID and team ID through protected deployment
   configuration. Keep the key out of Git.
3. Approve the APNs HTTP/2 transport. Evaluate the host's HTTP/2-capable client
   or a pinned dependency against the deployment constraints.

Real delivery requires a physical iPhone proof after those gates. Use the fake
sender for local verification. See [server watch code](../watches.py),
[native watch code](../ios/Volta/Volta/StationWatch.swift) and
[watch tests](../tests/test_watches.py).

## Out of scope

Reservations, arrival prediction, iOS background polling, web push, price alerts
and App Store submission.
