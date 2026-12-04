# Volta SPA DOM contract for QA

Use role and accessible-name locators for user journeys. Use stable data
attributes for assertions on evidence and state. When a contract changes,
update the corresponding QA scripts.

## Shell / layout

Treat the results panel as the primary surface, including when WebGL or tiles
fail. Use `section.discovery-panel`, `[data-result-scroller]` and
`button.mobile-view-toggle` to scope list and layout checks. Exercise real touch
or grabber input for sheet gestures. Programmatic scrolling is useful for
virtualization checks. Use the actual canvas bounds for map geometry checks.

## Header (inside the panel)

Scope the result heading to the panel. Read `[data-search-area]` separately
from the inventory count. Test theme and location through the named controls.
Use synthetic feedback fixtures for permitted screenshot cases.

## Your EV

Use `#vehicle-panel` for the nonmodal drawer, and
`section.ev-station-estimate` inside source details. Exercise manual, example,
simulated, connected and stale readings as distinct fixtures. Check the planning
target without sharing real vehicle data or issuing a vehicle command.
[Vehicle integration contract](vehicle-connection.md).

## Search

Use the search combobox and named suggestions listbox. Check the active option,
rather than treating loading, failure or no-results rows as choices. Use
`qa_search_debounce.js` for stale-query and keyboard intersections.

## Filters

Use `openFilters`, `openPriceFilters`, `setMaxPrice`, `setFilter` and
`closeFilters` in [the browser harness](../scripts/qa_browser_harness.js).
Use role/name for chips because their text also includes descriptions. Use
native keyboard events to exercise the range, and work in integer cents through
the shared helper. Check focus return to each real opener. Use
`qa_price_slider.js` and `qa_liquid_glass_ui.js` for filter, keyboard and
accessibility journeys.

## Status row / banners

Find driver guidance with `[data-driver-guidance][role="status"]`. Use
`qa_public_live_status.js` for attributed disclosure and fresh-to-stale
behavior, and `qa_web_design_audit.js` for production presentation across
themes and sizes. Use synthetic responses. Endolla and Spirii disclosure
distinguishes validation/publication from a connector's last transition.

## Station list (virtualized)

- Only mounted cards exist in the DOM. Scope to `[data-station="<id>"]` and
  scroll the results scroller to reach other rows. Use the API for inventory
  coverage.
- Read `[data-card-caution]` by accessible name for the full caution list.
  Check `[data-source-tier]` and the individual facts in
  `[data-availability]`; whole-card text can concatenate adjacent facts.
- `[data-connector-summary]` summarizes listed hardware. Use Details to
  verify the original ports and their attributable conditions.
- Use `[data-station-source]` for named exact charger actions and
  `[data-google-maps]` for listing/search actions. Test the destination
  and evidence independently.
- Verify charging and parking claims independently in Details. Automatic
  image loading requires approval for the specific image.

## Footer

Use `qa_agent_connection.js` for clipboard success and fallback. Copying is
a setup step. Check that the feedback never implies a live connection. Keep
the Data honesty and legal/support links in the pinned app footer, reachable
inside the Android app.

## Map extras

Use rendered or runtime evidence for the canvas price pills and clusters.
Map geometry, a visible point, price authorization, live status and eligibility
for directions are separate assertions. Use `qa_maplibre_runtime.js` for real
MapLibre behavior.

## Flows for tests

- Use Playwright's geolocation permission and mock coordinates for nearby flows,
  or choose a geocode suggestion. Cover delayed location, city and map choices
  independently with `qa_startup_location_recovery.js`.
- Use `page.route()` fixtures for API failure or freshness changes. Use the
  shared empty MapLibre style for semantic tests and the dedicated outage
  script for blocked provider style or tiles.
- Run the relevant scripts against a locally built app using the
  [verification guide](../README.md#verify-the-affected-work).
