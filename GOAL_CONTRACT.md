# Volta Go product goals

Help drivers decide where they can charge now, affordably and without a parking
surprise. Put trustworthy free options first, then cheap options. Show how to use
the charger, which sources support each claim, and where coverage is uncertain.

## Work priorities

- Stabilize request behavior and data refresh before expanding live coverage.
- Improve the map, list and detail around routing decisions, including source-backed
  leads and degraded or offline states.
- Expand free-first inventory and community evidence in independently verifiable
  slices. Check current rights, scope and evidence before adding a source.
- Keep subscription activation and new platforms outside launch scope unless requested.

Use the [backend contracts](docs/backend-engine.md) for source and evidence decisions.
Review a dated plan against current code and receipts before resuming it.

## Completion evidence

Verify the affected behavior and update its QA records. For an integrated release
candidate, verify the offline suite, relevant browser/API contracts, the matching
native build and tests, and source/data integrity. Follow the
[release runbook](RELEASE_RUNBOOK.md), [deployment guide](DEPLOY.md) and
[App Store owner gates](docs/appstore/README.md) for the public release. Require
current deployment and Apple evidence, reviewed legal/source rights, and authentic
TC-051 field and TC-056 native VoiceOver proof. Keep failed receipts and existing
test assertions intact. Continue independent work while a release gate is blocked.

## 5. Experience quality

Use the [design system](docs/design-system.md) for the affected journey. Inspect
rendered visual changes and the relevant accessibility states. Measure Simulator
cold launch to first meaningful content against the 1.5-second target. Distinguish
draft localization from reviewed translations.

## 6. Subscription design

Keep the paywall off until the owner approves product configuration, pricing,
agreements, legal hosting and release prerequisites. Paid value is the curated,
corroborated experience. Safety warnings, evidence labels and fail-closed behavior
apply to everyone. Use StoreKit metadata for prices and offers. The intended
seven-day trial depends on approved configuration and eligibility. A lapse must
leave an active route intact. Keep purchases tied to the Apple ID without
introducing a Volta account.

## 7. External actions

Use the authorization already given. Prepare artifacts before requesting any
missing approval. Distinguish signing, upload, processing, Internal group
assignment, installation, App Review and public availability in release evidence.
Pricing, agreements, banking/tax, legal certifications, credentials, spend and
production changes require the appropriate owner authorization. Local preparation
and read-only checks can proceed.
