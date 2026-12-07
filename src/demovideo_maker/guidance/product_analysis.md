# Product analysis

Adapted from DemoVideo product-analysis v1.3.1. Preserve the method; the CLI,
not an internal Agent/server runner, owns the artifact and completion protocol.

Analyze what the product actually changes for users and produce a selectable,
evidence-backed capability catalog. Separate product users from video viewers.
Trace intent → implementation/operation → useful outcome. Do not select the final
feature subset, story, scenario, shots or material treatment here.

Inspect actual entrypoints and supplied sources. Install/build/start the product
only as needed for genuine minimal observation. Do not run broad test suites,
coverage or routine lint merely as product analysis. Reading tests is not runtime
evidence. Distinguish observed behavior, code inference, documentation and mocks.
Missing footage is a production gap, not grounds to omit a defining capability.

For each meaningful capability retain a stable ID, concise title, user job,
friction, mechanism, visible demonstration, evidence, capture status and limits.
The contract requires id/title/evidence; additional descriptive fields are allowed.
Record prerequisites, consumed data and shared-state effects in capability_relations,
with concrete evidence and unknowns. Same application/account is not proof of a
causal dependency, and unrelated filenames are not proof of independence.

Read-only exploration normally needs observations and still images, not continuous
recording. Before a write/complex/hard-to-reproduce operation useful for production,
record the full starting state, input, action, execution and stable result. Keep
the original untrimmed. Do not replay a successful write just for another take.
Dedicated trials can retain exploratory recording. Never collect credentials.

Save product_name, summary, full features catalog, capability_relations and
limitations. Evidence strings should retain actual source/operation references.
Submit using the execution ID; do not pretend user approval or wait in the stage.
