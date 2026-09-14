# GodValley: a simpler everyday workflow (historical)

**Superseded in part:** the user requested a fuller professional workspace. See
[UI_DELIVERY.md](UI_DELIVERY.md#professional-workspace-correction-latest) for the
current navigation, overview, invoice controls and Settings layout. The protections
and readability requirements below remain in effect.

Implemented 7 September 2026. The design goal is that a first-time user can find
the next action without knowing accounting software terminology. This has been
checked in a browser, but understanding by a class 10 student has not yet been
measured with real users.

## Product focus

Keep the daily promise clear: **upload a file → check its details → send to Tally**.
GodValley should help users complete this reliably before adding more permanent
menu choices.

TaxOne's public [data entry feature page](https://taxone.vyapar.com/data-entry-automation-feature)
describes bank statement and invoice upload, suggested accounts, human checking,
and transfer to Tally. Its [GST feature page](https://taxone.vyapar.com/gst-reconciliation-feature)
also advertises GST comparison and connected filing workflows. These public
descriptions informed the priorities; this is not a reproduction of its private
interface or a claim of complete feature parity.

| Main menu | What the user does |
| --- | --- |
| Home | Choose a bank statement or invoice, or reopen a recent bank file |
| Bank statements | Upload a bank file, check its entries and send checked entries |
| Invoices | Upload or enter purchase bills, sales invoices, credit notes or debit notes |
| Check records | Compare a bank file with Tally, or invoices with a GST portal file |
| Settings | Manage the profile, firm, team, plan, appearance and Tally setup |

## What changed

- Replaced the long grouped sidebar with five entries. Old URLs still work.
- Removed dashboard metric cards, repeated shortcuts and the setup checklist.
  Home offers two clear starting choices, three steps, pending bank work and
  recent bank statements.
- Replaced the permanent connection controls with one **Connect Tally** button.
  Its dialog keeps company selection, connection status and optional automatic
  updates. Settings retains full connection setup with labelled inputs.
- Combined purchase and sales navigation into **Invoices**. The invoice type
  selector also retains credit and debit notes, with explanatory text.
- Kept company and invoice type visible. Moved source and dates into **More
  filters**, and CSV/template downloads into **Spreadsheet options**. Active
  source/date filters remain described when the disclosure is closed.
- Bank statement filters start closed. A visible **Filters applied** label and
  **Clear filters** action prevent active filters from becoming invisible.
- Used **Needs checking**, **Ready to send**, **In Tally**, **Approve details**,
  **Check this**, **Checked**, **Money in/out** and **Send to Tally** in place of
  technical status words. Internal API values are unchanged.
- Moved charts and Tally account options into a dismissible **More options** menu
  on bank review. Widened date columns and made the review toolbar wrap on phones.
- Invoice details and amounts stay visible. Bill references and stock items use
  optional sections that open when already populated. Tax account choices open
  when a tax amount exists, so required allocation fields are not hidden.
- Settings opens a simple directory of tasks. Saved account choices, detailed
  Tally account/item editing and earlier invoice imports live under **More tools**.
- Kept the GodValley brand and comfortable type scale: 16 px base/primary inputs,
  15 px navigation/table text, 13–14 px supporting text, with browser text
  preferences respected.

## What remains protected

Removing clutter does not remove company scope, human approval, tax allocations,
original files, audit events, optimistic edit revisions or duplicate protection.
An entry becomes checked only after a successful API response. Posted invoices
remain locked. Uncertain posting results still require checking recorded Tally
acceptance before another attempt. Portal documents remain comparison inputs
and cannot be posted as books invoices.

No new runtime dependency was added. This pass reuses existing React, Router,
icons and dialog infrastructure, and native disclosure elements. Unused dashboard
and navigation styles were removed. See [CODE_QUALITY_PLAN.md](CODE_QUALITY_PLAN.md)
for the wider code and library work.

## Verification

All browser interaction used synthetic records on a loopback preview. No real
Tally entry, payment, account or user record was changed.

- 17 routes checked at 320, 390, 768 and 1440 px: 68 layout checks, with no
  page-level overflow or render failures. Dense tables scroll inside their own
  containers. A separate visual check caught and corrected a clipped mobile
  review toolbar that page-width measurement alone did not detect.
- Desktop and mobile Home, invoice controls, bank review, navigation, connection
  setup and Settings inspected. Light/dark theme switching verified.
- More options opens, closes with Escape, stays above surrounding content and
  opens the correct bank chart. Mobile navigation closes after selecting a page.
- Statement filters retain an active indication when hidden. GST-file mode
  disables manual entry and removes bulk sending.
- Failed bank verification stays pending with sending disabled; retry succeeds.
- Failed invoice approval retains edited values and does not enable sending;
  successful retry changes the status and exposes **Send to Tally**. Posted
  invoice inputs inherit disabled state from the protected fieldset.
- Manual invoice optional sections start collapsed. Existing tax allocations
  open automatically. Closing a changed draft prompts to keep or discard edits.
- Home shows a failed-load message and recovers through **Try again**.
- Frontend lint, production build and startup bundle budget pass. Nine frontend
  behavior tests, 50 Python/API tests against disposable PostgreSQL, and Ruff pass.

These are local regression and usability inspections, not a production
certification or an accessibility conformance audit. The latest bundle size is
recorded in [UI_DELIVERY.md](UI_DELIVERY.md).

## Recommended next product decisions

1. Test with three first-time users, including someone with class 10 education.
   Ask each to find a company, upload a sample file, correct one detail and explain
   which entries are ready to send. Use a disposable Tally company for the final
   send. Observe without coaching. Record completion, wrong-company choices,
   hesitation and terms they cannot explain.
2. Treat zero wrong-company sends and zero accidental duplicate sends as launch
   gates. Set a proposed usability target of completing the core task in five
   minutes without help; this target has not been measured yet.
3. Promote a tool out of More options only when users repeatedly need it in the
   daily task. Remove a feature only after checking actual usage and its accounting
   responsibility. Keep source evidence and recovery controls even if rarely used.
4. Add inline help for terms that users struggle with before adding a large
   onboarding tour. Test demand for Hindi or another local language before
   maintaining another complete translation.
5. Keep provider-dependent features out of the main menu until they work end to
   end. Connected GST/IMS filing, direct Vyapar sync and WhatsApp workflows remain
   open in [DELIVERY_STATUS.md](DELIVERY_STATUS.md). The current comparison screens
   do not imply that a GST return has been filed.
