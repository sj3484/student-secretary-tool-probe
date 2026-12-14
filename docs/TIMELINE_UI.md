# Timeline product UI preview

Review-only design branch based on `ui/student-secretary-feedback` (PR #39). No database migration or scheduling-policy changes.

- Warm paper, ink, and terracotta visual theme with local system fonts.
- Today combines real due dates, confirmed study sessions, and protected times; it never creates a plan by opening the page.
- Right-side chat stays available across all seven views. Narrow screens stack the workspace and chat.
- Tasks, Calendar, Plan, Needs details and Activity keep their existing actions. The real preferences form now has its own tab.
- Gmail authentication, sync, range reading, sample sync, results and sign-out are available from the header. Gmail remains read-only.
- Existing task detail editors, duplicate decisions and plan approval safeguards are retained.

Run the app as documented in README. Use Today, then Tasks/details, Preferences, Calendar and Plan while checking that chat stays available. Open the header Gmail menu to test sign-in and date selection. Use the sample inbox without Google authorization.

The separate `codex/chat-delete` feature is not included in this UI branch. This PR is for design review and must not be merged automatically.

Validation: `python -m unittest discover` — 404 tests passed. Checked the welcome screen and desktop/narrow layouts in the browser. The Today screen follows the real current date; the reference screenshots’ sample task names and dates are not hard-coded.
