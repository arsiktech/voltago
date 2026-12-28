# Volta Go iOS — native SwiftUI client

A native iPhone client for Volta Go. Use the [design system](../docs/design-system.md)
and [shared backend evidence contract](../docs/backend-engine.md) for UI changes.
Place search works worldwide. Live coverage depends on the regional feeds.

## Requirements
- iOS 18.0 or later (iPhone XS/XR and newer), so drivers on older iPhones are covered. The
  only iOS 26+ APIs (Liquid Glass, and StoreKit's refund-type revocation detail on 26.4+)
  sit behind `#available` checks with standard fallbacks.
- Check layout changes on an iPhone SE (3rd generation) with the iOS 18.6 runtime, an iPhone 17
  Pro and a Pro Max on iOS 27, in light and dark, at default and accessibility text sizes.
  `VoltaUITests/ScreenshotTourUITests` walks overview → search → city → detail → price filter
  and attaches a screenshot at each step; set `TEST_RUNNER_TOUR_BASE_URL` to use a running
  backend and `TEST_RUNNER_TOUR_OUT` to also write the PNGs to a folder.
- Xcode 27 with the iOS 27 SDK and Swift 6.4 compiler. The project's Swift 5 language
  compatibility mode is separate from the compiler version; changing that mode
  requires a concurrency migration and native verification. Record the exact
  Simulator runtime build used for evidence rather than assuming it matches the
  newest device OS patch release.
- The Volta Go backend running (`PORT=8773 python3 server.py` from the repo root).

## Run in the Simulator
```bash
cd ios/Volta
xcodebuild -project Volta.xcodeproj -scheme Volta \
  -destination 'platform=iOS Simulator,name=iPhone 17 Pro' build
# or just open Volta.xcodeproj in Xcode and press Run
```
Debug builds share the Mac's loopback, so their default base URL
`http://127.0.0.1:8773` works as-is. Grant location (or
`xcrun simctl privacy <sim> grant location tech.arsik.volta`) and set a simulated
location (`xcrun simctl location <sim> set 39.4699,-0.3763`) to see the live near-me mode.

Use `NearbyLoadingUITests` to verify nearby discovery while live requests are pending.
Run it serially on the Simulator whose location was set above so Xcode does not create an
unconfigured parallel Simulator clone.

## StoreKit subscription tests

The supported target is an iOS 27 Simulator. Run subscription tests serially because
`SKTestSession` mutates process-wide StoreKit state:

```bash
cd ios/Volta
xcodebuild -project Volta.xcodeproj -scheme Volta \
  -destination 'platform=iOS Simulator,name=iPhone 17 Pro,OS=27.0' \
  -parallel-testing-enabled NO \
  -only-testing:VoltaTests/SubscriptionTests test
```

Do not weaken, mock, skip, or expected-fail purchase and entitlement assertions for runtime
convenience. If StoreKitTest is broken in the installed iOS 27 runtime, record that as a toolchain
blocker and move to a newer Xcode/iOS 27 runtime pair.

For `xcodebuild -project`, the scheme's `../../VoltaTests/Volta.storekit` references resolve
from the project's embedded workspace, not from the scheme file's directory.

## Paywall verification

Follow the [owner approval gates](../GOAL_CONTRACT.md#6-subscription-design).
Hermetic Debug UI coverage uses `-VoltaUITestPaywall` and optional
`-VoltaPaywallDebugState <state>`. Verify the selected release branch with the
final hosted terms and privacy destinations.

## Debug on a real iPhone
1. Open the project in Xcode, set your personal team under Signing & Capabilities, Run.
2. Start the backend on the Mac **bound to all interfaces** (loopback-only is unreachable
   from the phone):
   ```bash
   HOST=0.0.0.0 PORT=8773 python3 server.py
   ```
3. Debug networking (no cloud needed): the device build defaults to
   `http://your-mac.local:8773`. Replace `your-mac` with your Mac's Bonjour name, or enter a
   LAN or VPN address (for example a Tailscale IP) in the in-app **Settings (gear)** sheet.
   It has presets plus a Test-connection button, so no recompiling to
   switch. This plain-HTTP/local-network surface is compiled into Debug only.

   ⚠️ Simulator quirk: the iOS Simulator cannot route into the host's Tailscale (utun)
   interface, so tailnet URLs fail **in the Simulator only** — use `127.0.0.1` there
   (the default) or the LAN IP. Real devices with the Tailscale app work fine.

## Configure a Release build

Release accepts exactly one bundled public HTTPS endpoint. The checked-in default is the
reserved fail-closed URL `https://configuration.invalid`; it deliberately loads no charger
data. Supply a real stable service at build time only after the owner has activated and
verified that endpoint:

```bash
cd ios/Volta
xcodebuild -project Volta.xcodeproj -scheme Volta -configuration Release \
  -destination 'generic/platform=iOS' \
  VOLTA_RELEASE_BASE_URL=https://your-stable-volta-service.example \
  VOLTA_PRIVACY_POLICY_URL=https://your-public-site.example/privacy \
  VOLTA_TERMS_URL=https://your-public-site.example/terms \
  VOLTA_SUPPORT_URL=https://your-public-site.example/support \
  archive
```

The service runtime accepts only the root of a public ASCII HTTPS hostname (an optional valid
port is allowed). Missing, malformed, HTTP, loopback/local/reserved, Unicode or punycode,
percent-encoded-host, IP-literal or legacy numeric-IP, credential-bearing, query-bearing,
fragment-bearing, and non-root values fail closed to `configuration.invalid`; there is no
fallback to Debug preferences or a private address. Hosted legal/support URLs use the same
transport and hostname boundary but may include document paths; missing or unsafe values are
not links. Release Settings is read-only and shows service status, hosted legal/support links
or an explicit pending state, and version/build. Real service/legal URLs and signing remain
owner gates before distribution; this repository does not invent or activate any of them.
The checked-in TestFlight candidate and last known Internal Testing assignment live in the
canonical `docs/appstore/testflight-state.json`. The timestamp build scheme prevents the prior
failure where a low build number uploaded but did not replace the version visible in TestFlight.
The assignment record does not claim device-install proof. Immediately before archiving, read the
current highest build in App Store Connect and run `qa_testflight_candidate.py` with both
`--highest-asc-build` and a fresh `--asc-checked-at`; then rerun with `--archive` against the actual
signed Organizer archive. An unsigned generic-device Release build is compile/structure evidence,
not `ARCHIVE_READY`, upload, or TestFlight readiness proof.

After location permission has been granted, the near-me-first flow uses location when the app
opens and when the user explicitly asks to find or rank nearby chargers. Coordinates go only
to the configured Volta service; the localized system-purpose string and in-app privacy summary
state that behavior directly.

## Architecture
```
Volta/            synchronized folder — new .swift files are picked up automatically
  VoltaApp.swift    @main entry
  AppState.swift    orchestration: overview/live modes, filters, fail-closed rules,
                    60s live auto-refresh, geocode search, CoreLocation
  VoltaAPI.swift    async client for /api/chargers (+overview/bbox) and /api/geocode
  Models.swift      Codable rows mirroring server.py enriched stations (+presentation
                    helpers ported from frontend/src/lib/format.ts, incl. the D-084
                    forward-compatible decision fallback)
  RootView.swift    map/sheet navigation: starts at the medium detent; accessibility text
                    sizes use the large sheet. Map prices require explicit verification;
                    unverified exact locations remain dots, with regional clustering.
  DiscoveryControls.swift  stable locate, search-this-area and settings actions;
                           accessible material fallback for map controls
  DiscoveryFilters.swift   price/power sliders and connector multiselect; filter state
                           lives in AppState, including clearFilters recovery
  SheetView.swift   persistent city-search field, visible discovery filters, recovery/status
                    panels and the full vertical list of ranked in-view stations
  AIConnectionView.swift  one-tap Copy AI prompt action, verified clipboard feedback and
                          failure-only manual copy; bundles the same setup text as the web
                          client from contracts/agent_connection_prompt.txt
  StationViews.swift  row card, availability breakdown (N free · M in use · K out),
                      decision pill / tier / corroboration badges, detail screen with
                      full provenance (claims, connectors, public sources, license,
                      attribution, transformation and source/retrieval dates). Compact
                      cards put availability and route facts on separate rows so neither
                      is squeezed into unreadable vertical text.
  StationActions.swift       shared map/detail action order: source check first unless
                             explicit route readiness makes Maps the primary action;
                             separate Google Maps listing/search action on every card/detail
  StationPresentation.swift  compact parking/access facts, separate from charging price;
                             full claim attribution remains in StationViews
```

Each card and station detail offers **View Google Maps** when `navigation.google_listing`
contains a Google place identifier or share link. Otherwise **Search Google Maps** uses
`navigation.google_search`, or builds a charger/name/address search near the coordinates
for older services. A search result needs a matching check; neither action adds charging
evidence or bypasses the existing out-of-service directions confirmation. Google ratings
and reviews remain on the linked Google Maps page rather than being copied into the app.

`AppState.clearFilters()` restores the launch defaults for free-only, maximum
price, connector types, minimum power and saved-only filtering. It preserves the
map area, saved charger records and source evidence; changing the live price cap
still uses the normal refresh path. `DiscoveryFilterTests` covers each filter and
preservation of discovery context. Run this class with the relevant native
decision/presentation tests when changing discovery controls. The focused source
contract is `python3 -m unittest discover -s tests -p 'test_ios_design_contract.py'`;
it checks UI wiring, touch targets, motion, accessibility and localization but
does not replace Simulator interaction or authentic VoiceOver evidence.

`CoreFlowsUITests` covers persistent discovery, filter recovery, station details and
light/dark rendering at normal and accessibility text sizes. `AdverseStatesUITests`
covers failed requests, denied location and cached/stale evidence. Run these classes
serially on the same compatible Simulator; the loopback stub supplies their data.
Discovery screenshots use the DEBUG-only `-VoltaUITestDiscoveryAppearance light|dark`
argument and assert the effective SwiftUI appearance before capture. Each test also
sets its text-size baseline explicitly. Release contains no appearance override.

## Your EV and connected vehicle readings

The discovery sheet opens **Your EV**, a native garage with a car selector, battery level,
remaining range, usable pack capacity, estimated available kWh, charging state, and a
50–100% planning target. Owner-selected photos use the system Photos picker, are downsampled
and re-encoded without EXIF metadata, protected on disk, and excluded from iCloud backup.
The default car image is labeled an illustration. Manual entries and missing charging
specifications can be entered without a provider connection; they stay local and are always
labeled **not live**. Provider readings cannot be edited.

Real connections require the same configured Smartcar service as the web app. The phone
opens an ephemeral `ASWebAuthenticationSession` at `/api/vehicles/native/start`, carrying a
SHA-256 challenge for a random in-memory verifier. After provider approval, the service
returns a 60-second, single-use ticket to the fixed `voltagovehicle://connection/callback`.
Only the matching verifier can redeem it at `/api/vehicles/native/exchange`. No OEM access
token, refresh token or Volta session cookie appears in the callback URL. The resulting
Volta cookie is kept in Keychain, scoped to the exact service origin, and sent through an
ephemeral URLSession that blocks redirects and bypasses caches. It is cleared on disconnect,
an expired/disconnected session, or an unauthorized response. Safari cookies are never
assumed to be URLSession cookies. Simulation data is explicitly labeled simulation.

Connected readings refresh no more than once per minute while the app is active. Freshness
comes from the vehicle's per-field observation deadlines, including on a stationary screen;
a new charging-state reading cannot revive an old battery reading. A missing or stale
usable capacity cannot be combined with a newer battery percentage. Current telemetry is
not persisted to the phone. The service endpoint and manufacturer coverage determine whether
real connection is available; there are no bundled provider credentials.

Station details add a planning estimate from the selected car and target. Minimum time uses
the actual matching connector's power capped by the vehicle's AC/DC limit; NACS needs an
explicit AC/DC port classification. Charging cost uses a verified current EUR/kWh tariff,
assumes 10% charging loss, and excludes parking, time and session fees. Missing or stale
inputs remain unknown. Vehicle context never changes station route-readiness or source
warnings. `VoltaTests/VehiclePlanningTests` covers freshness, units, incompatible/unknown
plugs, charging limits, targets and the native callback boundary.

The implementation was checked with the Python iOS design/release source contracts in the
development environment. That environment has no Xcode, Swift compiler or Simulator, so
native compilation, device rendering, Photos interaction, Keychain interaction and a real
provider approval still require validation on macOS with the configured service.

## Localization

Use literal string catalog keys. At `String`-typed helper call sites, use
`String(localized:)` so Xcode can extract the text. Keep localized labels out of
station decision and eligibility logic.

Spanish and Russian are drafts pending owner and native-speaker release review.
Keep availability evidence, listed prices and observation age distinct in every
locale.
