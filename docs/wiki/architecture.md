# Architecture

The [HTTP backend](modules/backend-server.md) serves the web application and
assembles shared station evidence for web, native iOS and read-only MCP. The
[evidence engine](modules/data-honesty-engine.md) allows a client to explain the
current decision and the provenance of each fact.

## Components

- [Live sources](modules/live-sources.md) and
  [intelligence ingestion](modules/intelligence-ingestion.md) supply evidence
  under the [backend contracts](../backend-engine.md).
- [Web queries](modules/frontend-spa.md), [web components](modules/frontend-components.md)
  and the [iOS client](modules/ios-client.md) present it to the driver.
- [QA evidence](modules/qa-regression.md) ties the verification to a candidate.
  Use the generators and preserve failing receipts for diagnosis.

## Risky Areas

Provider surfaces can change shape or refuse requests. Diagnose source degradation
before drawing coverage conclusions. Browser tests of the virtualized list see
mounted rows. Use the API when you need to verify the complete result set.
