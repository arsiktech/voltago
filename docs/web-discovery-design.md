# Web discovery design

The 2 October 2026 redesign made search and results the primary workspace.
Keep charger name and charging price prominent. Separate content with borders
and reserve elevation for floating controls and filters. Keep the startup map
framed to the useful area. Current visual rules live in the
[design system](design-system.md).

## Reference decisions

- Airbnb's search-first structure and Electroverse's quick filters informed the
  balance of immediate search, common constraints and a dedicated filter dialog.
- AllTrails' complementary map and list informed the full-list mobile mode.
- Apple's materials guidance informed glass on small controls and solid evidence
  surfaces.

## Interaction ownership

Let the results panel own discovery so search, region selection and filters
continue when the map fails. Use the geographic result area for camera framing.
Both region shortcuts and explicit location choices need to survive late map
initialization. Review any basemap compatibility fix against the provider's
style rules and preserve valid layers and filters.

## Verification paths

Use the [browser QA entry points](spa-dom-contract.md) and
[source-bound receipt workflow](../README.md#refresh-source-bound-qa-receipts).
Before merging a discovery redesign, run frontend tests, lint, build, the
real map runtime check and the full browser contracts.
Compare rendered desktop and mobile results in both themes against the reviewed
starting evidence.
