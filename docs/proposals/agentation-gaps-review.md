# Independent review: Agentation gap proposals

## Decision

Build three bounded improvements, in this order: **modal compatibility (with a reproduction gate), correct route identity, and an honest declined state**. Do not build feature parity. Defer automatic pickup acknowledgement, text selection, freeze, grouping, watchers and deep DOM traversal; drop editor links for this workflow.

| Proposal | Verdict | Value here | Realistic effort, including verification |
| --- | --- | --- | --- |
| 1. Picked up / declined | **Implement with changes:** declined only; defer pickup | Medium for an honest terminal outcome; low for a read receipt | M (2–4 days), including safe status writes and UI consistency |
| 2. Modals | **Implement with changes:** reproduce first, then fix the demonstrated cases | High when a modal blocks all annotation | M for native dialogs; broader library support can become L |
| 3. Selected text / accessible name | **Defer** until repeated copy-edit friction | Medium, but existing text and HTML already help | M for reliable selection; true accessible names are a separate scope |
| 4. Freeze | **Defer**; reject global timer wrapping as designed | Medium for transient UI, weak coverage from this design | M for limited visual pause; L for dependable scheduling interception |
| 5. Enclosed elements / group pins | **Defer both phases** until concrete repeated use | Low–medium; drawings plus one explanatory note already work | S–M for bounded enclosure; M–L for complete group editing |
| 6. Feedback watch | **Defer**, coordinated with the roadmap | Useful only when fallback delivery is actually troublesome | M–L for reliable claims, events and delivery semantics |
| 7. Hash routes | **Implement with changes:** fix per-pin route transport too | Low for hash routing alone; medium correctness value for existing multi-page batches | S–M, excluding shared browser harness |
| 8. Editor links | **Drop** for this workflow | Low; agent is the editor | S for a prototype, M with remote-path and security handling |
| 9. Shadow roots / iframes | **Defer**, and split the two | Low absent a web-component/iframe app | M for open roots; L for reliable frame support |

These are engineering estimates, not evidence of demand. No production usage sample demonstrates that any optional feature saves time on every batch.

## Evidence and limits

Reviewed the proposal, `screenshot-inbox/README.md`, `ROADMAP.md`, the agent skill, overlay, Vite integration, server/store/CLI, inbox UI, `inboxapp/plans.py` and `inboxapp/util.py`, and the feedback tests. References below identify the reviewed code, not proposed symbols.

Baseline checks run successfully:

- `python3 -B -m unittest discover -s screenshot-inbox -p 'test_*.py'`: **100 tests passed**.
- `node --test screenshot-inbox/annotate/test_vite.mjs`: **8 tests passed**.

These do **not** validate overlay interaction. Neither `playwright` nor `puppeteer-core` resolves from this worktree. No browser reproduction was performed; in particular, native-dialog failure is supported by code plus browser semantics, and third-party focus-trap failure remains a hypothesis. Do not describe either as an observed regression from this review.

Browser semantics were cross-checked against MDN's [dialog reference](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog) and [popover reference](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Global_attributes/popover). A modal dialog makes the rest of its document inert; a shown popover enters the top layer and avoids ancestor clipping. Neither establishes universal compatibility with application focus management.

I did not inspect Agentation implementation source or independently authenticate the proposal's upstream commit/version inventory. Its feature list is context, not proof that we need those features. Implementers must independently write our code, CSS and copy; no Agentation source or text is an implementation input.

### Architecture and security constraints

The overlay executes in the application's browser origin. The Python app and CLI run on the remote box; SSH forwards browser-facing loopback ports. Browser work must not require access to an unforwarded dev-box hostname.

The three existing cross-origin feedback paths are explicit (`screenshot_inbox.py:135`, `:1340`). Writes still require `X-Screenshot-Inbox`; the allowed preflight lets loopback app pages send it (`:1354`, `:1374`). Status responses are filtered by sending origin and optionally Vite root, not by tab or agent session (`:1468`). This is not authentication against other trusted-localhost applications. Preserve those rules, `--no-deliver`, and same-origin-only plan/whiteboard writes. None of the recommended work needs a new cross-origin path or broader bind address.

## Proposal-by-proposal review

### 1. Pin lifecycle: picked up and declined

**Claim verified in part.** `PIN_STATUSES` is exactly `open`, `done`, `question` (`screenshot_inbox.py:131`); `set_pin` can append a reply without changing status (`:1087`). There is no explicit pickup record or honest terminal refusal. However, it is not true that the agent has *no way* to communicate refusal: it can already leave a reply on an open pin. The missing capability is closing that pin without calling it fixed. Workmux acceptance is already shown to the user, but is not evidence that an agent read or began the task (`:1779`).

**Design problems.** Non-TTY stdout does not identify an agent, and printing does not establish ownership or work beginning. Redirected human reads, JSON inspection, failed shell commands and unrelated automated readers would produce misleading receipts. `latest` can fall back to another checkout (`:2086` onward); automatically acknowledging that batch would make a misleading claim about its reader. A read should remain read-only. If pickup later proves useful, use an explicit CLI acknowledgement with a truthful label such as “acknowledged,” never infer it from `isatty()`.

The hidden cost is status integrity. `Store.lock` is a process-local `threading.RLock` (`:672`); both `set_pin` and `answer_pin` read before acquiring it (`:1087`, `:1110`). Separate agent CLI processes and the server can overwrite each other's read-modify-write updates. Atomic replacement prevents torn JSON, not lost conversations (`inboxapp/util.py:97`). Automatic writes on ordinary reads would amplify this existing weakness. Plans already demonstrate a cross-process file lock (`inboxapp/plans.py:60`).

“Declined counts as closed everywhere” also needs a defined distinction: `question` is unresolved but waiting for the user, while polling currently watches exactly `open` (`annotate.js:1303`). The inbox's Open filter also means exactly open, while its section total counts everything not done (`web/inbox.js:1018`, `:1109`). Do not silently redefine all these as the same count. Mixed done/declined batches must not disappear from every filter or be labelled “all fixed.” Older already-loaded overlays can encounter new states for longer than a deploy; server and script being shipped together does not update an open tab.

**Value and verdict.** Implement **declined with a required nonblank reason**, safe writes and consistent UI. Use a neutral “Reopen” action, not “Do it anyway,” which can misleadingly imply that safety or architectural objections should be ignored. Defer pickup until real ambiguity about whether an agent has received work recurs. The complete lifecycle proposal is not an S change; allow M even for this narrower, properly tested slice. No security-policy expansion is needed.

### 2. Overlay inside modals and native dialogs

**Code supports the native failure; no observation yet.** The host is appended to `<html>` (`annotate.js:1428`) with a huge z-index (`:122`), not to the top layer or inside a dialog. That cannot defeat native modal inertness. The focus-trap claim is less certain: the shadow root stops bubbling `focusin`/`focusout` (`:975`), but document capture listeners run earlier. Different traps inspect `document.activeElement`, containment or composed paths differently. Stopping propagation is neither proof of failure nor proof of compatibility.

**Feasibility.** A descendant host rendered as a manual popover is a plausible native-dialog fix, not a complete “any modal” design. The last `[aria-modal=true]` in DOM order is not necessarily the active focus scope; native modal DOM order is not opening/top-layer order either. Some libraries inert or hide siblings, portal nested content, or use capture-phase outside-interaction handlers. A body-only observer misses host placement under `<html>` and some removals. A tick that exists only while the toolbar is open cannot rescue a closed floating button removed with its old modal subtree.

Reparenting also affects application CSS/observers, focus, popover state and framework reconciliation. Explicitly reset popover UA margin, border, padding and sizing so viewport coordinates remain correct. Avoid repeated hide/show or moving on every tick, which can reorder top-layer surfaces and steal focus. Closing a dialog may hide it without removing its children; connectivity alone is insufficient. The proposed fallback of accepting clipping may still leave the tool unusable and must be documented rather than advertised as full support.

**Value and verdict.** High-value compatibility work, **implement with a reproduction gate**. First prove native failure with the actual overlay. Fix native support and only the focus-trap cases reproduced by tests. A hand-written trap does not establish Radix/shadcn compatibility; test a real supported library before claiming it. M is plausible for bounded native support plus tests, not for all modals. The fix stays browser-local and needs no CORS change.

### 3. Pin selected text and the accessible name

**Gap real, benefit overstated.** Inspect intercepts pointer input through the glass (`annotate.js:132`, `:838`), and `addPin` stores only a 160-character flattened element string, HTML, selector and source (`:503`). There is no selection metadata. But a normal pin already carries text and HTML; many short typo notes are greppable today. Attributes such as `aria-label` and `alt` can already occur in the HTML snippet (`:254`); they are not invariably dropped, only not extracted into dedicated fields.

**Feasibility.** Selection is a useful independent feature, not an S tweak. The generic `[data-tool]` CSS must explicitly exclude text mode. A synchronous `pointerup` reader can see unfinished/stale selection; editor focus can collapse it. Backward selections, wrapped lines, multi-node ranges, repeated phrases and whitespace make “last rect” and substring context ambiguous. A common ancestor may be `<body>`, creating poor source/HTML context. Passive glass restores application links, drags and selection handlers too. Require a new selection begun while the tool is active, snapshot it before focusing the editor, ignore overlay/editable selections, and bound text/context independently rather than relying only on generic `clamp()`.

The proposed name precedence is not the accessible-name algorithm: `aria-labelledby` normally outranks `aria-label`; native labels, button text, hidden referenced text and role restrictions matter. Calling a few attributes “the accessible name” gives false confidence. Capture explicitly labelled hints if needed; defer computed accessibility until there is an actual requirement. All new page text remains untrusted agent input and must be escaped/quoted in the UI and bounded on the server.

**Value and verdict.** **Defer** until copy edits repeatedly cannot be located from existing pins, especially long paragraphs or repeated phrases. Then build selected text alone, with keyboard-selection and backward-drag tests; keep accessibility a separate proposal. M is realistic for selection across common desktop interactions, with mobile and editable controls explicitly out of scope. Same transport/security model, but more page content is collected.

### 4. Freeze the page

**Gap real; advertised outcome unsupported by the design.** There is no freeze facility, and capture is asynchronous (`annotate.js:1034` onward). Moving content can change between pinning and capture. However, lazy timer interception cannot stop a toast's already-scheduled removal or an interval installed at app startup—the most important use cases. A recurrent animation-frame loop may eventually call the wrapped function, but a library retaining the original reference will not. Promises, network responses, workers and state updates continue.

**Risks and cost.** Queueing every interval callback creates an unbounded backlog and replay burst. Cancellation, numeric handles, string callbacks, callback arguments, nested scheduling, receiver semantics and teardown need correct handling. Replaying overdue callbacks in arrival order is not generally equivalent to pausing time. Delayed freeze has additional scheduling races. Saving the overlay's timers protects its own loops, not renderer-library timers loaded later. Paused/completed/replaced animations and previously paused media must retain their original states; rejected media play promises must be handled. A 400 ms sweep permits visible motion and changes the state before it is caught.

**Value and verdict.** **Defer** until actual transient-state annotation is blocked. Reject global timer monkey-patching as proposed. A future bounded “Pause animations/media” experiment could be M: preserve playback state, resume on every exit, exclude overlay effects, explicitly say timers and application logic still run. For fleeting toast content, a captured screenshot can already be annotated outside the live overlay. A dependable full-page freeze is L and conflicts with the no-app-change/bookmarklet model. No CORS change, but substantial application-integrity risk.

### 5. Boxes that list enclosures, and group pins

**Gap real; workaround omitted.** `endShape` samples a box's centre (`annotate.js:770`); `attach` chooses a single pin (`:788`), and one pin describes one element. But one box around three cards plus a note “make these three cards equal height” is already expressible; three separate pins are not required. The screenshot is especially helpful here.

**Feasibility.** Phase A is the stronger half, but “fully enclosed topmost” may return wrapper containers, icons or text nodes' containing elements rather than the intended cards. Scanning every DOM rectangle can force costly layout on large pages; hidden, zero-size, clipped and offscreen elements require rules. Exclude the overlay itself, cap traversal work as well as output, use deterministic order, signal truncation, and collect geometry at drawing time (not only at Send after navigation). If quick source lookup returns an ancestor source, label it accordingly. Generic `clamp()` limits lists to 2,000, not 12 (`screenshot_inbox.py:257`); enforce feature-specific caps server-side if introduced.

Phase B needs much more than Shift+click: member removal, duplicate handling, undo, selection state, source lookup races, member disappearance/HMR, screenshot outlines, draft restore and sent-pin/reply rendering. Current summaries do not preserve members (`screenshot_inbox.py:1008`). “Source lookup in the background” must survive deselection without applying stale results.

**Value and verdict.** **Defer both**, with Phase A first if agents repeatedly identify the wrong elements inside user-drawn boxes. Only build Phase B after repeated requests for non-contiguous groups that boxes and a note cannot express clearly. S is optimistic for A with performance tests; M–L for B's complete lifecycle. Data collection grows but needs no new endpoint or cross-origin permission.

### 6. `feedback watch` for sessions workmux cannot reach

**Gap verified.** Delivery is by checkout and workmux handle, with explicit fallback reasons for dialogs, multiple agents and missing/exited agents (`screenshot_inbox.py:1779`). `ROADMAP.md` already plans publisher-specific plan delivery, plan waiters and a pi inbox bridge. Feedback watch is not a substitute for directing plan decisions to their publisher.

**Design not ready.** A live PID and a fresh file do not prove the process is the intended watcher (PID reuse), that it will consume the event, or that its owning agent will be awakened by a background shell tool. Claude Code completion notifications and pi background-process behaviour need separate end-to-end demonstrations. Do not report “sent” just because a watcher file exists.

The design has no atomic claim/ack protocol. Two watchers can both print a batch; a crash after workmux is skipped can lose notification. Registration can race with Send. One-shot exit can miss a second batch. Answers update status rather than creating batches, so scanning batch creation times does not find them; labels restart after clear, and timestamps are not durable event cursors. Watchers must preserve exact batch IDs, answer events and routing, handle timeout/cleanup/signals, and never consume another checkout's events. The overlay currently assumes a successful delivery contains `worktree` (`annotate.js:1411`); adding `via: watch` alone is insufficient. Broad watchers without `--here` create additional routing ambiguity.

**Value and verdict.** **Defer** until clipboard fallbacks repeatedly interrupt this developer, then design it with the roadmap's wait/bridge mechanisms. The inbox has already been partially modularized (`inboxapp/`), but feedback remains in the main module; do not infer that the roadmap's split prerequisite is fully satisfied. Prefer a pi bridge for pi-specific delivery failures and a demonstrated completion-notification waiter for Claude Code. Safe local files fit the security model; command-executing callbacks or browser-selected agent sessions do not follow from this proposal. S–M covers a polling prototype, not dependable delivery; allow M–L.

### 7. Hash routes

**Verified, with a larger existing bug.** Draft key, pin/drawing filtering and navigation tick use `location.pathname` (`annotate.js:38`, `:509`, `:557`, `:757`, `:889`). Hash routers therefore collide. But replacing those expressions alone does not fix sent replies: `batchOf` strips `path`, `_feedback_summary` drops each pin's existing `url`, and `ghostPins` applies the batch URL's pathname to every pin (`:1174`, `screenshot_inbox.py:1008`, `annotate.js:1314`). A multi-page batch already shows every reply on the page where Send happened. Shapes lose their route entirely in serialization. This directly qualifies the “already ahead: several pages” claim.

**Required changes.** Define one route function that accepts a URL, including `#/` and `#!/` hashes but not ordinary anchors. Keep query parameters out for now; query-routed views need a separately documented policy. Preserve per-pin and per-shape route identity in persisted batches and per-pin status summaries, with legacy fallback to pin URL then batch URL. Navigation and reply rendering must use that identity, not only the current global location.

The draft key is computed once at script startup, whereas one in-memory draft intentionally spans pages. Turning it into a dynamically changing per-route storage key risks losing cross-page drafts or restoring duplicates. Keep a stable tab/workspace draft container that includes individual item routes, with a documented legacy migration. Root-scoping is preferable when Vite context exists, since applications can reuse one localhost port. Do not intentionally discard unsent work as the proposal permits.

**Value and verdict.** **Implement with changes.** Hash-only value is low without a hash-routed app; fixing route integrity for the already-supported multi-page workflow justifies doing the combined bounded change now. No endpoint or origin-policy change; S–M plus shared browser tests, not a one-file search/replace.

### 8. Open the source in your editor

**Gap verified.** Source is plain text in the editor and inbox details (`annotate.js:600`, `web/inbox.js:1343`).

**Feasibility and security.** The browser's URL handler runs on the developer's laptop, while source paths belong to the remote box. Template syntax, remote authority, symlinks, nested Vite roots, absent bookmarklet context and browser prompts need real Remote-SSH testing. Source paths are relative to the Vite root (`feedback_markdown`, `screenshot_inbox.py:1932`), not necessarily the checkout's top-level “home”; joining the latter can open the wrong file in a monorepo. Both the path and claimed home are page-controlled, so confinement beneath an untrusted home is not proof that a source path is trusted. An explicit supported scheme/template policy and safe DOM construction would still be required.

Serving a machine-specific template through public classic-script `/annotate.js` exposes it to sites that can load that script, not just CORS-authorized feedback readers. Avoid adding machine-specific globals casually. Proper segment encoding must not encode the remote authority or let hostile path/query characters reshape the template. Clicking only is a useful safeguard, not complete validation.

**Value and verdict.** **Drop from this gap-closing effort.** Agent source lookup already exists and the agent performs edits; editor links add setup and attack surface for rare human navigation. Re-propose separately only if human source inspection becomes a frequent workflow. S is plausible only for a happy-path prototype; robust remote-path support is M. No reason to extend CORS for it.

### 9. Shadow DOM and same-origin iframes

**Gap verified.** `elementAt` is document-scoped (`annotate.js:220`), selectors use document uniqueness and `parentElement` (`:233`), and re-resolution uses `document.querySelector` (`:541`). No recursive traversal exists.

**Feasibility.** Split the problems. Open shadow roots require root-scoped selectors, nested-root chains, composed ancestry and explicit closed-root fallback. Frames require owner-document/window-aware style and source lookup, border/padding/scroll/transform coordinate conversion, frame navigation/reload handling and pointer-event boundaries. The existing glass can hit-test through a frame, but passive interactions and frame scrolls are not automatically observed by the outer document. “Source lookup works unchanged” is unsafe: `locate` uses page context and dev-server URLs, not a general per-frame environment (`annotate.js:366`, `:434`). A same-origin frame can still contain a separately served app/root.

The proposed chain punctuation is not native CSS and may collide with selector contents; use a structured root/frame chain with readable formatting, not string splitting. Update drafts, hover, ghost replies, member metadata if ever added, capture and source attribution together. Catch both inaccessible and sandboxed frames, and leave cross-origin/closed roots opaque. Never proxy a frame to bypass browser origin restrictions.

**Value and verdict.** **Defer** until a real app uses open-root components or a framed preview and annotating the host is insufficient. For Storybook, opening the preview URL directly may remove the need. M is plausible for open roots; reliable iframe support is L, not an add-on to that same M estimate. Inbox CORS stays unchanged, but browser same-origin constraints remain independent requirements.

## Review of “already ahead”

1. **Screenshots:** useful advantage, but not “every batch carries a picture.” `capture: none` is supported and capture can fail; markdown explicitly reports none (`annotate.js:37`, `screenshot_inbox.py:1967`). One batch captures only the sending viewport, not all pages contributing pins.
2. **Drawing:** verified. Attachment is heuristic and single-pin, not guaranteed semantic association (`annotate.js:788`). No need to match Agentation here.
3. **Exact source lines:** verified for supported JSX stamping, not every DOM element. The runtime stamps host elements when source metadata exists; non-JSX/generated/library elements use fallback/ancestor locations (`annotate/vite.mjs:67`, `:86`). Keep those qualifications.
4. **No change to the app:** verified for the wrapper/bookmarklet paths; explicitly adding the plugin is a config change. `apply: 'serve'` protects normal Vite builds (`vite.mjs:110`), not a universal guarantee that copied integration code can never leak into production. CSP and browser mixed-content policy can prevent bookmarklet loading.
5. **Checkout-aware push:** verified, but checkout is not session identity. Exactly one *other* agent can accept work; acceptance is not reading or ownership. The roadmap already acknowledges this class of misdelivery for plans.
6. **Visible conversation:** verified in overlay and inbox, with origin/root/path and polling limits. Multi-page ghosts are currently misattributed; see proposal 7.
7. **Any agent:** CLI/skill portability is real; automatic push still depends on workmux recognizing the agent. Background wake-up is not universal. No MCP registration is necessary for current use.
8. **SSH fit:** verified with two forwarded ports. Do not assert Agentation inherently requires wider origins/binding: a browser-facing localhost app and loopback service can also be tunnelled. Our setup is already documented for this deployment; that is the advantage.
9. **Several pages per batch:** verified for collecting pins and a batch note, **not** for complete route-aware replies, drawing provenance or a screenshot per page. Fix the first two under proposal 7; document the screenshot limitation.

## Review of “not worth closing”

1. **Layout mode:** agree to defer; boxes/notes are sufficient until actual wireframing work demands more. The cost of a palette and manipulation semantics is disproportionate.
2. **MCP:** agree not to add another transport now. Disagree that it only adds waiting: structured tool discovery/results and standardized subscriptions are additional benefits, just not compelling here. Pi's current CLI compatibility is not an argument that MCP is intrinsically incompatible with pi.
3. **Webhooks:** agree; no identified consumer. Reconsider only when an actual external integration needs events.
4. **Intent/severity:** agree; natural-language priority is enough for one developer. Add structured triage only after batch size creates demonstrated missed priorities.
5. **Copy formats, app name, props/callbacks:** agree not to reproduce embedding APIs. Keep the existing clipboard fallback usable; transport fallback is not merely cosmetic copy-format parity.
6. **Self-driving critique:** agree not to route autonomous critique through user pins now. Disagree with “an agent that can see the page can fix it”: seeing is not proof of authority or correctness. Separate agent-authored critique could be useful later, but needs a distinct identity so it cannot masquerade as user feedback.
7. **Live SSE:** agree polling is sufficient. The description is incomplete: `waiting()` polls for open pins, not question-only batches, and permits closed-toolbar polling for this tab's sent work (`annotate.js:1303`). Drawings-only/note-only batches lack a pin completion lifecycle. SSE alone solves none of those semantics.
8. **Draggable toolbar / seven-day drafts:** agree to defer long-lived drafts, which also extend retention of potentially sensitive page content. Toolbar obstruction and lost drafts are separate issues; closing the bar prevents using it. Reconsider compact/repositionable controls after an observed obstruction, independently of seven-day persistence.

## Implementation brief — recommended scope, in order

This section is the handoff. Implement independently, without copying Agentation code, CSS or prose. Preserve localhost-only deployment, existing CORS paths and write-header checks, origin/root filtering, clipboard fallback and `--no-deliver`. Keep changes limited to the three slices below; deferred features are not prerequisites.

### 1. Demonstrate and fix modal compatibility

**Goal:** use the actual overlay to inspect, type and send within a native modal without breaking the app outside annotation mode.

**Implementation requirements**

- First add a minimal repeatable browser fixture/test that loads the real overlay, calls native `showModal()`, and attempts real pointer/keyboard annotation. Record whether the current overlay fails. If it unexpectedly works, preserve the passing regression test and investigate before changing placement.
- For a demonstrated native failure, support moving the single existing shadow host into the active native modal and rendering it through a manual popover where supported. Determine active nesting/opening order rather than choosing the last DOM node. Handle opening, closing-without-removal, nested dialogs, replacement and host disconnection. Restore the host to `<html>` when appropriate, including while the toolbar is closed; do not lose drafts or leave duplicate hosts/observers.
- Reset popover UA layout so host coordinates stay viewport-based; preserve focus and state during moves. Never disable the application's focus trap or remove its inert attributes globally. Do not change the app's dialog itself into a non-modal surface.
- Add a capture-phase focus-trap fixture. Only add library-specific adaptation after reproducing failure with the actual supported library; do not claim universal Radix/shadcn support from a synthetic trap. Document unsupported older browsers rather than claiming clipped fallback is equivalent.
- Use static fixtures and an explicit browser-test command in the annotate package. A test inbox must bind a free loopback port, use a temporary data directory and disable delivery. Serve fixtures from a different loopback port so tests exercise actual CORS. Set capture preference to `none`, block incidental CDN requests, and use real DOM input rather than forced clicks that bypass inertness. The test runner needs a resolvable browser automation library; an `npx playwright` executable alone is not an importable dependency. Document setup. Local missing-tool skips may be explicit, but the validating run must execute the tests rather than pass entirely by skipping. No broad test-platform migration is needed.

**Acceptance tests**

- Native modal already open when the overlay opens, and modal opened while the overlay is active: target can be pinned, a multi-character note including punctuation can be typed, Send persists the expected batch, and focus is not stolen.
- Close/hide/remove the modal, then annotate ordinary content. Repeat with nested dialogs opened in an order different from DOM order and with a transformed/overflow-clipped modal. Verify pin/toolbar positioning, draft retention and a single host.
- Close the toolbar before removing the modal, then reopen via shortcut/floating control. It remains recoverable.
- When annotation is closed, normal modal Tab/Escape behaviour, focus restoration and outside-click handling still work. Synthetic trap behaviour is tested; any claimed real-library support has its own demonstrated test.
- Successful save and denied/unreachable inbox retain existing behaviour; the fixture never calls real workmux. Browser/Popover fallback support is accurately documented.

### 2. Preserve route identity end to end, including hash routers

**Goal:** draft pins, drawings and sent reply ghosts stay on their originating route, even when a batch spans pages.

**Implementation requirements**

- Add one URL-based route-key function: pathname plus a hash beginning `#/` or `#!/`; ignore ordinary anchor hashes and queries. Use it for item creation, filtering, navigation detection and ghost rendering.
- Preserve route metadata on each pin and drawing through draft storage and `batchOf`. Include pin route identity in `_feedback_summary` and `/api/feedback/status`. Read legacy pin URLs before falling back to batch URL; legacy drawings without provenance must be treated as unknown, not assigned invented history. Keep origin/root scoping server-side and ignore malformed/cross-origin item URLs for placement.
- Keep one stable draft container for the existing cross-page draft, scoped to the app/root when known. Migrate the old startup-path key when available; do not switch storage keys on every navigation, duplicate drafts or intentionally erase unsent notes. Document the limits of legacy migration.
- Render per-pin page/route context and per-drawing provenance in agent Markdown when different from the batch page. Keep screenshot semantics explicit: one capture of the sending viewport, not all routes. Do not fabricate multiple screenshots.

**Acceptance tests**

- On a fixture, pin/draw on `#/a`, navigate to `#/b`, pin/draw again, and return. Each item appears only on its own route; the other-page count is correct. Repeat for `#!/` and ordinary pathname navigation; normal `#heading` changes do not split routes.
- Send the combined batch from B. Persisted item routes, status-summary routes and Markdown retain A/B provenance. Replies for A appear only on A, including after reload and selector reuse on B. Include a legacy batch whose pin URL differs from batch URL.
- Restore a cross-page unsent draft after reload on another route, migrate a legacy draft when its key is available, and verify no duplication/loss. A reused port with a different known Vite root does not restore the wrong root's new-format draft.
- Missing/malformed legacy metadata does not crash; other-origin/other-root status remains excluded. Existing old batches and plain-anchor pages still work.

### 3. Add declined as an honest terminal outcome, without read receipts

**Goal:** an agent can close a pin with a reason without falsely saying the UI was fixed; the user can reopen it.

**Implementation requirements**

- Add `declined` to accepted pin states. Require a trimmed nonempty `--reply` when setting it, enforced in the store as well as CLI validation; append it to the conversation. Leave all ordinary reads, `latest`, `list` and JSON output read-only. Do not add automatic pickup, `isatty` detection or `--peek`.
- Use a per-batch cross-process file lock around the entire read-modify-write for both agent status changes and user answers. Re-read inside the lock; preserve unrelated pins and conversation entries. Atomic replacement alone is insufficient. Follow the existing plan-lock convention without refactoring unrelated storage.
- Define terminal states as done/declined; question remains unresolved but user-waiting. CLI totals and Markdown must distinguish completed from declined, not say “Every pin is done” for refused work. Preserve the existing distinction between waiting-for-agent polling and question filtering. Mixed terminal batches remain discoverable through explicit Closed/Declined filter semantics and accurate counts.
- Update inbox and overlay labels/marks, reply counts, notifications, conversation popup and reopening. Declined is not announced as done. Provide a neutral “Reopen” action requiring a user explanation; it uses the existing answer endpoint and preserves the refusal reason. Keep unknown states non-crashing in the updated UI and document that old loaded tabs may require reload.
- Update the skill: decline with a concrete reason when not implementing, question when clarification is needed, never equate declined with fixed. Add README state/count documentation. No new HTTP endpoint or pickup fields.

**Acceptance tests**

- Store/CLI reject absent or whitespace-only decline reasons without modifying data; a valid reason persists status and thread. Reading through a terminal, pipe or `--json` produces no status write.
- CLI listing, Markdown and inbox filters/counts cover all-done, all-declined, mixed done/declined, open/question mixtures and legacy batches. No refused batch is called fixed or hidden from every filter.
- Browser polling announces declined once with its reason, styles it distinctly, and stops agent-wait polling when all pins are terminal. Reopening preserves the thread, sets open, resumes polling and produces the normal answer-delivery/clipboard behaviour. Test with delivery disabled too.
- A synchronized multi-process test makes CLI updates and a server answer contend on one batch; no pin update or thread entry is lost. Do not substitute a single-Store/thread-only test for cross-process safety.
- Retain existing origin/root status isolation and the restriction that cross-origin answers belong to batches submitted by that same page origin. Run the documented Python suite, Vite tests and the new browser tests with an actual installed browser. Review the final diff for accidental feature expansion.
