# UI delivery — 7 September 2026

The accounting workspace now uses a consistent visual system and clearer daily
workflows. This delivery covers the interface and its local regression checks;
it is not a certification that every integration or competitor feature is ready
for commercial rollout. The remaining product work is in DELIVERY_STATUS.md.

## Real API quality follow-up — 8 September 2026

Page headings now share a common baseline and inset. Statement filters and
pagination no longer compete for space inside the table. Complete From/To dates
replace clipped date ranges; filename search works at the database layer.
Companies & masters exposes the selected Tally company and offline saved data,
with frequent master types directly visible and additional types in a menu.

Added side-by-side GST invoice comparison, source-document links, fuller CSV
workpapers and an explicit action to create a books draft from a verified portal
record. The source and history remain linked. The copied invoice needs its own
verification. Fixed the actual API's empty-list bug when optional dates were
blank. A dedicated Security tab supports protected password changes and readable
validation errors; existing profile names are preserved.

Verification uses `scripts/ui_demo.py`: actual FastAPI routes, actual PostgreSQL
migrations/storage and generated records in a private disposable schema. The
preview ignores `.env`, uses a generated signing secret and keeps integrations
unconfigured. No real user credential was changed.

- 62 backend tests pass, including real PostgreSQL migration/lifecycle tests,
  concurrent authentication counters, last-admin races, optional date filters,
  filename search and API/session revocation boundaries.
- Ruff, full frontend lint, frontend behavior tests and the Node 24.20.0
  production build pass. The suite defines nine frontend behavior cases in two
  test files; the runner in this environment reports two passing files.
- Startup JS is 426.34 kB minified / 140.54 kB gzip, below the 150,000-byte gate
  (previous professional UI: 426.08 kB / 140.46 kB gzip).
- Responsive inspection covered 18 routes at 320, 390, 768 and 1440 px: 72 checks
  with no page-level horizontal overflow or render failure. Dense tables retain
  their own horizontal scrolling. Statement review includes its back button in
  the header; the other desktop heading insets align at 290 px. The final statement
  and master changes received 12 additional checks at those same four widths,
  also with no overflow or render failures. Temporary viewport overrides were reset.
- Through the real API UI: sign-in, GST mismatches, comparison/source links,
  portal-to-books creation, audit history, invalid-total rejection and corrected
  verification were exercised. A generated sales CSV was uploaded through the
  native file chooser and persisted as an editable draft. Filename search and
  offline company/ledger selection were also checked. The mobile invoice footer
  remains usable.
- Password validation and revocation are covered at HTTP and database boundaries;
  the browser form was inspected. A successful browser password-change submission
  was not completed. Live Tally acceptance and provider workflows remain release
  gates, as described in [QUALITY_RELEASE_PLAN.md](QUALITY_RELEASE_PLAN.md).

Removed the unused Vite starter stylesheet after checking imports. No runtime
dependency was added. The temporary PostgreSQL runner and Node LTS download are
QA tools outside the application dependency graph.

The duplicate inline ledger-creation form and XML-escaping helper were removed
after checking their callers. Create ledger now opens the existing shared master
editor with the active company. State is retained as an optional field and uses
the shared XML builder's escaping. Ledger creation and alteration therefore share
one validation path instead of maintaining a second, less complete form.

## Professional workspace correction (latest)

The previous five-link simplification went too far for the intended accounting
workspace. This pass selectively restores useful structure while retaining the
GodValley brand, readable text and accounting safeguards.

- Grouped navigation now exposes Accounting, Reconciliation and Workspace.
  Purchases, Sales, Bank reconciliation, GST reconciliation, Companies & masters,
  Team members (admin only), Billing & usage and Settings have direct entries.
- Overview uses actual API metrics, a review queue, recent statement filenames
  with company/date context, connection status and focused shortcuts. Missing
  metric values display a dash. The upload shortcut opens the statement dialog.
- Invoice source and date filters, summaries, CSV export, templates and import
  history are visible again. Draft, Verified and Posted labels provide a
  consistent progression. Portal inputs remain excluded from Tally posting.
- Settings has permanent section tabs and a structured profile form, with theme
  and workspace tools alongside. Mobile layouts stack the same controls.
- Neutral backgrounds, restrained indigo accents, grouped summaries and consistent
  spacing provide useful information density. Optional invoice detail sections
  and the focused connection dialog remain; they still expose populated data.
- Removed superseded simple-home and settings-directory styles. No new runtime
  dependency was introduced. The shared responsive grid explicitly allows table
  containers to shrink, fixing clipped dashboard review counts on phones.

[SIMPLE_UI_PLAN.md](SIMPLE_UI_PLAN.md) is retained as a historical record; its
five-link navigation and minimal home/settings layout are superseded by this
section. The remaining integration work is still in DELIVERY_STATUS.md.

Latest verification: 50 Python/API tests and 9 frontend behavior tests pass;
Ruff, full frontend lint and production build pass. Startup JavaScript is
426.08 kB minified / 140.46 kB gzip, below the 150,000-byte gate (previous minimal
UI: 139.32 kB gzip). Responsive checks covered 17 routes at 320, 390, 768 and
1440 px, with no page overflow or render failures. Dense tables scroll inside
containers. Overview, purchase list, invoice dialog, Settings and statement review
were visually inspected; upload open/Escape/query cleanup, mobile navigation,
portal posting restrictions and theme switching were checked using demo records.

Figma was connected and a draft file created, but automatic approval review
blocked the page capture/export pending explicit permission to share the preview's
visible data. The exported design is not a completed deliverable. The local UI
is implemented and independently checked. Temporary capture scripting was removed
from the build; no Figma script was added to application source.

## GodValley branding and readable defaults

The product now displays **GodValley**, with **godvalley.ai** in the navigation
brand. Sign-in, browser titles, the favicon, checkout, API display messages and
the Windows bridge's display/installer names use the new brand. The deployment
blueprint already references the purchased domain; this change does not deploy
the application or modify DNS. Windows packaging needs a rebuild to ship its
updated display name.

Replaced the scattered 9–13 px interface fonts with shared rem-based typography:
13 px captions, 14 px supporting text, 15 px navigation/table text and a 16 px
base and primary input size at normal browser settings. The root uses 100%, so
browser font preferences still work. Buttons and form controls have more room;
the sidebar is 260 px wide. The bridge settings use one form card, wrapping
actions and a single field column on narrow screens. No CSS zoom or new dependency
was introduced.

Existing browser-storage keys, voucher remote IDs, bridge journals, registry IDs
and packaged executable paths retain their legacy identifiers. Renaming those
would require a migration and could lose settings or weaken duplicate protection.

Measured on the team page: navigation and table text increased to 15 px, column
headings to 13 px, and the root/body to 16 px. The follow-up checked 12 routes at
320, 390, 768 and 1440 px, and corrected the narrow Settings action-row overflow.
The mobile navigation and expanded bridge settings were also inspected visually.

## Delivered

- A shared application shell with grouped navigation, a collapsible sidebar,
  mobile navigation, a skip link, route titles and accessible connection settings.
- Consistent light and dark surfaces, typography, spacing, forms, buttons, status
  labels and responsive tables. Removed the external font request; system fonts
  keep the interface usable when a font service is unavailable.
- An overview using actual API metrics, recent statements, useful shortcuts and
  setup steps derived from company, bridge and import state.
- Purchase and sales libraries with company/source/period filters, search, status
  filters, pagination, summaries, exports and a prominent first-company state.
- Invoice review in a native dialog: grouped accounting fields, source access,
  tax ledger allocation, line items, activity, save/verify/post actions and
  explicit protection for posted or uncertain records. Dirty edits receive a
  discard prompt. Validation feedback scrolls into view.
- GST and bank reconciliation workspaces with dated comparison forms, result
  counts, status filters, readable differences, exports and loading/empty/error
  states. Changing comparison inputs clears the old result. Candidate matches
  remain clearly identified as suggestions for review.
- A grouped Tally master form that resets values when company, type or action
  changes. Stock items use stock groups; redundant unit/group requests were
  removed. Saving reports the target company explicitly.
- Statement upload uses a native dialog, including keyboard focus containment,
  Escape behavior and a company menu that remains interactive inside the dialog.
  The minimized processing control is keyboard-accessible.
- Team management uses persistent errors, prevents repeated overlapping updates,
  offers a focused removal dialog and links directly to the firm invite settings.
- Billing displays the returned plan name, capacity, limits and usage. Repeated
  hardcoded seat/transaction counts were removed. Missing limits no longer appear
  as unlimited, and failed loads have a retry action. Metering itself is unchanged.
- Sign-in and registration received consistent presentation and input names.
  Google sign-in now uses the already-installed @react-oauth/google component;
  the custom hidden button overlay and manual SDK rendering were removed.
- Shared page error boundaries, native modal focus restoration, dismissible
  announced notifications, reduced-motion preferences and explicit component
  prop contracts. Context hooks are separate from provider components.
- The production build rejects lazy page modules without a default export. This
  closes a gap where an empty page could compile successfully and crash at runtime.
- Statement review no longer marks verification successful before the API accepts
  it. Rejected verification remains pending. Failed edits and failed initial loads
  are visible, and bulk selection uses a keyboard-accessible checkbox.

## Verification

All browser checks used a loopback preview with synthetic companies and records.
No live Tally posting, real payment, user deletion, registration or credential
change was performed.

| Check | Result |
| --- | --- |
| Full frontend ESLint | Pass: zero errors, zero warnings |
| Production build using Node 24.20.0 | Pass |
| Startup JS budget | 140.46 kB gzip (426.08 kB minified); below the 150,000-byte gate |
| Missing page export | Intentionally empty invoice module fails the build; restored module passes |
| Frontend behavior tests | 9 individual tests pass |
| Python/API regression suite | 50 tests pass against disposable PostgreSQL |
| Ruff | Pass |
| Responsive route checks | 12 screens at 320, 390, 768 and 1440 px; no remaining page-level overflow or render crashes |
| Desktop/mobile visual inspection | Overview, documents, invoice editor, upload drawer, masters, reconciliation, billing, sign-in and registration inspected |
| Native dialogs | Invoice editing/discard prompt, mobile navigation, connection settings and upload company picker exercised |
| Reconciliation | Populated results, status filtering and clearing results after date changes exercised |
| Load failures | Overview, companies, statements, billing, team, review and analytics show failure feedback |
| Retry | Billing and statement review recover when the fixture API becomes available |
| Rejected verification | A simulated HTTP 503 leaves all 12 fixture rows pending; the error stays visible |
| Invoice save and protection | Failed save retains edits and review status; retry enables posting only after verification; posted/uncertain records remain locked |
| Empty company list | Setup action is presented and invoice creation is unavailable until a company exists |
| Shared color pairs | Primary/secondary/muted text and semantic status pairs exceed 4.5:1 in both themes |

The responsive checks measure page layout and render stability. Dense accounting
tables intentionally scroll within their own containers. They do not substitute
for testing every interaction on every device. Color-pair checks are not a full
accessibility conformance audit.

## Library and performance decisions

- Reused React Router, Lucide, Framer Motion, React Dropzone, Recharts and the
  existing Google OAuth library. Native dialogs supply focus containment without
  another modal package. Removed duplicate Tally button style builders.
- Added a direct, exact prop-types 15.8.1 dependency (MIT), already present
  transitively and compatible with this project's React 18 runtime. It documents
  component contracts and resolves the existing lint backlog. It does not replace
  server-side validation or authorize accounting actions.
- Used Prettier 3.9.6 from the official npm registry as a temporary formatting
  tool; it was not added to the application dependencies.
- The pre-UI optimized startup bundle was 136.37 kB gzip. The UI remains around
  140 kB gzip, with route-level lazy loading and the size gate intact.

## Before commercial launch

Run acceptance checks in staging with the configured identity/payment providers
and a disposable Windows/Tally company. Cover extraction failures, source-file
previews, concurrent edits, posting recovery and payment/webhook reconciliation.
Verify keyboard and screen-reader behavior with representative users and test
supported browsers on actual devices. Confirm monitoring, support/contact routes,
backups and deployment configuration. The broader integrations and maintenance
items in DELIVERY_STATUS.md and CODE_QUALITY_PLAN.md remain open where stated.

## Bank review redesign — 8 September 2026

The bank review table now uses professional Debit/Credit columns, readable 15px
entry text, consistent alignment, optional filters above the table, page-scoped
selection and an explicit transaction editor. Unnecessary per-row dropdowns,
In/Out labels, resize controls, decorative row badges and duplicate filters were
removed. Light/dark and mobile layouts use existing theme tokens and native dialogs.

Validation for this pass: Ruff passes; all 70 Python tests pass, including the
explicit disposable PostgreSQL suite; frontend lint, 15 named JavaScript behavior
cases across three passing test files, production build and the startup bundle
budget pass. Review chunk: 40.16 KB minified / 13.26 KB gzip, down from 83.82 / 23.16.
Startup JavaScript: 426.61 KB / 140.66 KB gzip, below the 150,000-byte gate.

Browser checks against the actual API and a private PostgreSQL schema covered:
opening a transaction, unsaved-change protection (including returning to the original value without a warning), assigning a custom/cached ledger, saving and verifying,
verification after reload, changing an amount and detecting a running-balance
discrepancy, blocking verification until correction, correcting and re-verifying,
selecting two entries and assigning their ledger in one operation, narration
search, date filtering for April 4–6, and traversing a 5,000-entry statement
from entries 1–50 to 51–100. Layout containment passed at 390, 768, 1280 and
1440 pixels; the mobile editor stayed within the viewport. No live Tally posting
was attempted. Remaining capacity/release work is explicit in
[BANK_REVIEW_AND_CAPACITY.md](BANK_REVIEW_AND_CAPACITY.md).

Final related-page layout checks also passed Statements, Statement analytics and
Companies & masters at the same four viewport widths (16 page/viewport checks
including Review). Google Identity logged an unregistered-origin error on the
local :5176 preview login; email/password sign-in worked. Google OAuth console
origins must be configured and verified for the actual production domain.

## Statement library information layout — 8 September 2026

The list now identifies the company first, with the original filename beneath it.
Bank name and masked account have their own column so users can distinguish the
correct company's account without reading a truncated metadata string. Statement
period, entry count and processing status are aligned separately. Processing date
moves beneath the status; its full timestamp remains available on hover. Duplicate
warnings, original-statement links, progress indicators and deletion confirmation
remain. Review links are keyboard accessible, and clicking ordinary row text no
longer causes accidental navigation while selecting or reading account details.

Removed the introductory workflow strip, monospaced metadata and duplicated filter
headings. Search and status remain visible; period, processed date and entry-count
filters open on demand. Filter popovers focus their first input and return focus to
the trigger on Escape. Phones show labeled statement cards with the bank details
visible. Tablet overflow stays inside the table's scroll region.

Removed unused statement-table selectors from the shared style sheets and moved
the replacement styling into the lazy statement route. Shared CSS changed from
91.35 KB / 16.46 KB gzip to 84.45 KB / 15.47 KB gzip. The route adds 6.04 KB /
1.56 KB gzip of CSS. Statement JavaScript is 107.64 KB / 30.37 KB gzip versus
107.35 KB / 30.44 KB gzip before this change. No dependency was added.

Verified against the real API with synthetic data: filename search, minimum entry
count, period and status filters, empty results, clearing filters, review navigation,
upload-dialog opening and Escape dismissal. Checked light/dark appearance,
expanded/collapsed navigation and layouts from 390px to 1,920px. Ruff, all 70 Python
tests using the disposable PostgreSQL database, frontend lint, frontend tests,
production build and startup bundle budget pass.

## Hybrid UI and implementation follow-up — 8 September 2026

The latest [implementation audit](IMPLEMENTATION_AUDIT.md) restores bank serials,
filename-first statement rows and optional running balances; preserves full-width
readable review; fixes menu overlap; and records invoice/reconciliation pagination,
manual-save, mapping and posting-recovery browser checks. Latest final checks:
156 Python tests, 23 individual JavaScript tests, Ruff, frontend lint and build
pass. Earlier delivery evidence above describes previous passes.
