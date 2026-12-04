# Volta Go design system

Use existing components, text styles and semantic tokens. Web values live in
[`index.css`](../frontend/src/index.css) and [`motion.ts`](../frontend/src/lib/motion.ts).
Native values live in [`Theme.swift`](../ios/Volta/Volta/Theme.swift). Review the affected
render and its accessibility states when changing behavior or a token.

## 1. Principles

Show availability, charging cost, parking cost and location in that order. Give
the driver a next action and keep search and results useful when the map drops
out. Use neutral ink and opaque content. Every added tap should earn its place.

## 2. Evidence semantics

Reserve green for Go now and the logo mark. Keep other decision pills tinted,
plain source tier and age visible, and corroboration and tariff schedules in
Details. Use one decision pill and at most one collapsed caution with a count.
Keep all cautions accessible and preserve the full conditions in Details even
when deferred evidence fails.

Keep charging and parking costs independently attributed. Show unknowns explicitly.
For a listed tariff keep the published unit, minimums and conditions attached.
Use a provider's name for an exact charger action and show broader evidence
as a named reference in Details.

## 3. Color

Use semantic tokens. Synchronize duplicated map and native drawing colors with
the tokens. Keep actions, selection, focus and battery controls neutral. Use
`--faint` for decoration or disabled states. Review contrast in both themes.

## 4. Typography

Use the native system font and Dynamic Type roles, including `.caption`
for map pills. Use ink on a tint and white on a solid Go pill. Reserve rounded
numerals for prices and use tabular figures for changing numbers or aligned
lists. Keep driver-facing text at least 11px on web or `.caption2` on iOS.

## 5. Shape, spacing, and layout

Use the existing control, card and pill shapes. Use a larger outer radius when
nesting surfaces and continuous corners on iOS. Use the existing spacing scale.
Keep search and quick filters pinned above one results scroller. Give results
the space before adding fixed controls. Maintain layout geometry in CSS on web.
Native details stay in the discovery sheet.

## 6. Materials and elevation

Keep evidence, prices, cards and sheets opaque. Use glass only on small floating
map controls and provide opaque fallbacks for unsupported APIs and accessibility
settings. Use borders to separate content and reserve prominent elevation for
dialogs and popovers.

## 7. Motion and micro-interactions

Use the shared motion presets to explain state changes. Use one press mechanism
per control so scales do not compound. Apply focus and keyboard feedback
immediately. Keep hover and selection changes from moving controls. Keep the
visible results during refresh, and settle status indicators after the change.
Reduce Motion keeps opacity or color feedback. Use haptics sparingly for selection
and route-ready confirmation. An iOS confirmation requires live route-ready
evidence.

## 8. Controls, sizing, and visibility

Use at least 44px/pt targets. Match control heights and give peer actions equal
widths. Keep one primary action per surface. Give icon buttons accessible names,
visible focus and a non-color selection cue. Aim for text contrast of 4.5:1
(3:1 for large text) and visible control boundaries at 3:1. State why a disabled
choice is unavailable. Use utilities for selected-state styling when the control
uses Tailwind utilities for its base colors.

## 9. Fewest taps

Keep the driver's context through filters, location changes and refreshes.
Put common price filters next to search and recovery actions next to an empty
or failed result. Apply reversible changes immediately and offer Undo. Keep
useful inventory during location failure, and require sign-in only for saved
charger actions. Keep device-location and viewport results out of offline storage.

## 10. Components

Extend the appropriate component before making another. Use lucide-react on web
and SF Symbols on iOS in place of emoji. Keep coverage and recovery copy compact
and actionable.

Use an owner's chosen vehicle photo or a clearly labeled generic illustration.
Distinguish manual, example, simulated, fresh and stale readings in presentation.
Keep vehicle readings separate from station authority. The charge target is for
planning. Review any new vehicle data collection or control with the owner.

## 11. Map

Use a neutral mark until evidence permits an availability or price claim.
Keep map labels to price with an optional short power hint. Preserve source
attribution. Region shortcuts change navigation, and the catalogue stays usable
through map or location failures.

## 12. Copy

Use a screen heading that names its purpose. Write short driver-facing
instructions. Prefer the backend's specific decision label and distinguish
charging from parking. Use Volta Go in the interface and Volta for the code
and bundle identifier. Use sentence case and keep English UI copy free of em
dashes. Distinguish stale from non-live evidence without duplicating explanations
on each card.

## 13. Before you ship UI

Review the driver's journey in light and dark on the affected sizes. Check
desktop and mobile web, default and accessibility Dynamic Type on iOS, and
the relevant keyboard, VoiceOver, Reduce Motion and degraded states. Run the
affected checks in the [verification guide](../README.md#verify-the-affected-work).

The [visual system](visual-design/volta-visual-system.md), [Liquid Glass pass](visual-design/liquid-glass-adaptation-2026-09-05.md)
and [web discovery pass](web-discovery-design.md) record earlier design decisions.
