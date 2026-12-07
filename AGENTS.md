# DemoVideoMaker development

- Keep creation/reasoning in the user's agent; do not add an embedded model client or hidden planner.
- Core business transitions live in src/demovideo_maker/core.py and are shared by CLI and HTTP.
- The CLI must operate without a running workbench. Static assets are packaged; no frontend dev server is required.
- stdout is a UTF-8 JSON result, stderr is diagnostic output. Preserve stable machine-readable error codes.
- New stage guidance must not refer to tools that do not exist in this package. Keep original method provenance.
- Preserve revision, lease, dependency and approval invariants. Never silently overwrite artifacts or source media.
- Run python -m unittest discover -s tests -v. Real browser/media tests are opt-in; see README.md.
- Do not publish, upload projects, install a global skill, or change user Agent settings without a request.
