# Product analysis and production direction

Adapted from DemoVideo product-analysis v1.3.1 and feature-selection v1.0.0.
The two methods now produce one artifact and one user review, not two stages.

Before analysis of an HTTP(S) product source, complete the workflow's source
access check using `demovideo browser open <project-id>`, attaching browser tools
to its returned CDP URL. This visible Chromium uses the same private project
profile as capture run. Do not use the client-embedded review browser for product
login: its authentication is not shared with recording Chromium. Inspect the actual page.
If authentication blocks the product, report login_required, show that browser
to the user and ask them to log in there. End the turn; do not wait indefinitely.
After the user returns, inspect the same browser session and report ready only
when actual product content is accessible. A login screen or public landing page
is not evidence of protected functionality. Never ask for passwords, MFA codes,
cookies or browser profiles in chat; never store them as project assets.

Analyze what the product changes for users using supplied sources and genuine
minimal observation. Separate product users from video viewers. Trace intent →
implementation/operation → useful outcome. Distinguish observed behavior, code
inference, documentation and mocks. Install/build/start only as needed; do not
run broad test suites or routine lint as analysis. Missing footage is a production
gap, not grounds to omit a defining capability.

Produce a full evidence-backed catalog with stable IDs, titles, user jobs,
friction, mechanisms, visible demonstrations, capture status and limitations.
Record capability relations, prerequisites and shared-state effects with evidence.
Do not infer causality from shared accounts or independence from filenames.

In the same pass, extract the user's communication goal and intended audience.
Preserve explicit instructions; mark inferred choices and unresolved questions in
limitations instead of inventing preferences. Recommend a feature subset that
teaches the core mechanism, balancing prerequisite context, duration and legibility.
There is no fixed count and no default all-selected rule. Preserve the full catalog
and user edits, including custom capabilities whose evidence is still unverified.

Recommend feature mode for independently valuable abilities taught in parallel
chapters; scenario mode for a real coherent task showing combined value. Do not
invent causality. Explain subset and mode separately. Do not write the final story,
scenario, shots or material treatment here.

Read-only exploration normally needs observations and still images, not continuous
recording. Before an authorized write or hard-to-reproduce production operation,
retain the full start/input/action/result and original footage. Do not repeat a
successful external write for another take. Login does not authorize other writes.

Submit one artifact: product_name, summary, features, selected_ids, product_users,
audiences, communication_goal, presentation_mode, selection_rationale,
presentation_rationale, capability_relations and limitations. Evidence strings
retain actual source/operation references. The user edits all of these on one
workbench page and confirms once; the next stage is story_design.
