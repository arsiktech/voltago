# Spec: location × source matrix

The matrix answers which sources list a charging location. Keep each claim
attributed to that source. Grey means proven absence and hatch means absence
is uncertain. A coverage cell makes no promise about availability or price.
A price-only source warrants a Restricted cell.

## Owner decisions (2026-10-24)

Use a column per source family. Improve identity matching before collecting more
data, and track the single-source share as the health metric. MCP v1 stays
unchanged. A read-only location-sources tool belongs to a separately approved MCP
revision. New collection requires owner approval and source-rights review.

## Clock evidence

Keep fetch, publication and source-change times distinct. Preserve unknown
clocks when the upstream meaning is ambiguous. For example, Navarra's
`timeStamp` dates response construction and its `BEGINLIFE` meaning is
undocumented. Zunder's `article:modified_time` describes the page rather than
its markers. Verify the provider's meaning before adopting a new clock.

The freshness margin accounts for timer jitter and build publication time.
Judge absence against the time of the request because the snapshot ages
in service. Use [matrix implementation and scope](../scripts/source_matrix.py),
[backend tests](../tests/test_source_matrix.py) and the
[web matrix tests](../frontend/src/components/SourceMatrix.test.tsx) for state,
clock and viewport behavior.

## Historical evidence (2026-11-06)

The 2026-10-24 matching baseline had 11,980 single-source locations out of 13,597.
Applying the freshness window to the 2026-11-04 production snapshot changed
515 grey cells to Unknown across 1,513 sampled locations. A healthy DGT cache
followed a 30-hour cycle in the candidate. At publication, the same sample had
no colour changes from the window. Reconcile these measurements with the current
build before claiming production freshness.
