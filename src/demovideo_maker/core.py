"""Transactional workflow core shared by CLI and the optional workbench server.

There is deliberately no model client, planner loop, or in-memory workflow owner.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
import uuid
from urllib.parse import urlsplit

from .errors import DomainError, require
from .stages import STAGES, WORKFLOW_VERSION, WORKFLOWS, guidance, stage_def, validate


def uid(prefix):
    return prefix + "_" + uuid.uuid4().hex


def now():
    return datetime.now(timezone.utc).isoformat()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class ClosingConnection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()


class Core:
    def __init__(self, data_dir=None):
        self.root = Path(data_dir or os.environ.get("DVM_DATA_DIR") or Path.home() / ".demovideo-maker").expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects(
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, brief TEXT NOT NULL,
                    source TEXT NOT NULL, mode TEXT NOT NULL, control TEXT NOT NULL DEFAULT 'running',
                    version INTEGER NOT NULL DEFAULT 1, workflow_version INTEGER NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS stages(
                    project_id TEXT NOT NULL, id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    state TEXT NOT NULL, revision TEXT, accepted_revision TEXT,
                    execution_id TEXT, lease_until REAL, input_signature TEXT, error TEXT,
                    PRIMARY KEY(project_id,id), FOREIGN KEY(project_id) REFERENCES projects(id));
                CREATE TABLE IF NOT EXISTS revisions(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, stage_id TEXT NOT NULL,
                    content TEXT NOT NULL, inputs TEXT NOT NULL, author TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, stage_id TEXT NOT NULL,
                    state TEXT NOT NULL, inputs TEXT NOT NULL, output_revision TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS approvals(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, stage_id TEXT NOT NULL,
                    revision TEXT NOT NULL UNIQUE, actor TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS assets(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL,
                    path TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL, metadata TEXT NOT NULL,
                    created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, type TEXT NOT NULL,
                    data TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests(
                    key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, project_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
                    state TEXT NOT NULL, result TEXT, error TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS host_bindings(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, client TEXT NOT NULL,
                    thread_id TEXT NOT NULL, host_id TEXT NOT NULL, context TEXT NOT NULL,
                    active INTEGER NOT NULL, created_at TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS active_host_binding
                    ON host_bindings(project_id) WHERE active=1;
                CREATE TABLE IF NOT EXISTS continuations(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, stage_id TEXT NOT NULL,
                    revision TEXT NOT NULL, binding_id TEXT NOT NULL, state TEXT NOT NULL,
                    error TEXT, created_at TEXT NOT NULL,
                    UNIQUE(project_id,revision,binding_id));
                CREATE TABLE IF NOT EXISTS review_requests(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, stage_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL, revision TEXT NOT NULL, continuation_id TEXT);
                CREATE TABLE IF NOT EXISTS source_access(
                    project_id TEXT PRIMARY KEY, state TEXT NOT NULL,
                    browser_ref TEXT, evidence TEXT, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS continuation_intents(id TEXT PRIMARY KEY, kind TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS change_requests(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    stage_id TEXT NOT NULL, revision TEXT NOT NULL, continuation_id TEXT);
                CREATE TABLE IF NOT EXISTS mode_change_requests(
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, from_mode TEXT NOT NULL,
                    target_mode TEXT NOT NULL, base_version INTEGER NOT NULL, state TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, consumed_at TEXT,
                    FOREIGN KEY(project_id) REFERENCES projects(id));
            """)

    def connect(self):
        db = sqlite3.connect(self.root / "app.sqlite", timeout=20, isolation_level=None, factory=ClosingConnection)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=20000")
        return db

    @contextmanager
    def transaction(self):
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _project(self, db, project_id):
        row = db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        require(row is not None, "NOT_FOUND", "Project not found.")
        require(row["workflow_version"] in WORKFLOWS, "WORKFLOW_VERSION_MISMATCH",
                "Project uses a different workflow definition; use its matching CLI version.")
        return dict(row)

    def _stage(self, db, project_id, stage):
        stage_def(stage, self._project(db, project_id)["workflow_version"])
        row = db.execute("SELECT * FROM stages WHERE project_id=? AND id=?", (project_id, stage)).fetchone()
        require(row is not None, "NOT_FOUND", "Project stage not found.")
        return dict(row)

    def _event(self, db, project_id, event, data):
        db.execute("INSERT INTO events(project_id,type,data,created_at) VALUES(?,?,?,?)",
                   (project_id, event, dumps(data), now()))

    def _inputs(self, db, project_id, stage):
        p = self._project(db, project_id)
        ordinal = self._stage(db, project_id, stage)["ordinal"]
        rows = db.execute("SELECT id,state,accepted_revision FROM stages WHERE project_id=? AND ordinal<? ORDER BY ordinal",
                          (project_id, ordinal)).fetchall()
        require(all(r["state"] == "accepted" for r in rows), "DEPENDENCY_NOT_READY", "Upstream stages must be accepted.")
        return {"brief_sha256": hashlib.sha256(p["brief"].encode()).hexdigest(),
                **{r["id"]: r["accepted_revision"] for r in rows}}

    def _refresh(self, db, project_id):
        rows = db.execute("SELECT * FROM stages WHERE project_id=? ORDER BY ordinal", (project_id,)).fetchall()
        upstream = True
        for r in rows:
            if r["state"] == "running" and (r["lease_until"] or 0) < time.time():
                db.execute("UPDATE attempts SET state='interrupted' WHERE id=? AND state='running'", (r["execution_id"],))
                db.execute("UPDATE stages SET state='ready',execution_id=NULL,error=? WHERE project_id=? AND id=?",
                           ("Execution lease expired. Inspect external side effects before retry.", project_id, r["id"]))
                self._event(db, project_id, "execution_interrupted", {"stage": r["id"]})
            elif r["state"] in ("locked", "ready"):
                db.execute("UPDATE stages SET state=? WHERE project_id=? AND id=?",
                           ("ready" if upstream else "locked", project_id, r["id"]))
            upstream = upstream and r["state"] == "accepted"

    def _invalidate_after(self, db, project_id, stage):
        ordinal = self._stage(db, project_id, stage)["ordinal"]
        affected = [r["id"] for r in db.execute("SELECT id FROM stages WHERE project_id=? AND ordinal>? AND revision IS NOT NULL", (project_id, ordinal))]
        db.execute("UPDATE attempts SET state='superseded' WHERE state='running' AND id IN (SELECT execution_id FROM stages WHERE project_id=? AND ordinal>?)",
                   (project_id, ordinal))
        db.execute("UPDATE stages SET state='locked',accepted_revision=NULL,execution_id=NULL,lease_until=NULL,error=NULL WHERE project_id=? AND ordinal>?",
                   (project_id, ordinal))
        if affected:
            self._event(db, project_id, "downstream_invalidated", {"source": stage, "stages": affected})
        return affected

    def create(self, name, brief, source="", mode="interactive", request_id=None):
        require(isinstance(name, str) and name.strip() and isinstance(brief, str) and brief.strip(), "INVALID_INPUT", "Name and brief are required.")
        require(mode in ("interactive", "automatic"), "INVALID_INPUT", "Unknown review mode.")
        source = str(source)
        fingerprint = hashlib.sha256(dumps([name, brief, source, mode]).encode()).hexdigest()
        with self.transaction() as db:
            if request_id:
                old = db.execute("SELECT * FROM requests WHERE key=?", (request_id,)).fetchone()
                if old:
                    require(old["fingerprint"] == fingerprint, "IDEMPOTENCY_CONFLICT", "Request ID already has different input.")
                    return {"project_id": old["project_id"], "reused": True}
            project_id = uid("p")
            db.execute("INSERT INTO projects(id,name,brief,source,mode,workflow_version,created_at) VALUES(?,?,?,?,?,?,?)",
                       (project_id, name, brief, source, mode, WORKFLOW_VERSION, now()))
            for index, stage in enumerate(STAGES):
                db.execute("INSERT INTO stages(project_id,id,ordinal,state) VALUES(?,?,?,?)",
                           (project_id, stage["id"], index, "ready" if index == 0 else "locked"))
            if urlsplit(source).scheme.lower() in ("http", "https"):
                require(urlsplit(source).hostname, "INVALID_INPUT", "Web source must have a hostname.")
                db.execute("INSERT INTO source_access VALUES(?,?,?,?,?)", (project_id, "unchecked", None, None, now()))
            if request_id:
                db.execute("INSERT INTO requests VALUES(?,?,?)", (request_id, fingerprint, project_id))
            self._event(db, project_id, "project_created", {"mode": mode})
        (self.root / "projects" / project_id / "workspace").mkdir(parents=True)
        return {"project_id": project_id, "reused": False}

    def list_projects(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT id,name,mode,control,created_at FROM projects ORDER BY created_at DESC")]

    def project(self, project_id):
        with self.transaction() as db:
            p = self._project(db, project_id)
            self._refresh(db, project_id)
            stages = []
            for row in db.execute("SELECT * FROM stages WHERE project_id=? ORDER BY ordinal", (project_id,)):
                s = dict(row)
                s.pop("execution_id")
                s.pop("input_signature")
                definition = stage_def(s["id"], p["workflow_version"])
                s["title"] = definition["title"]
                s["content"] = self._revision(db, s["revision"])["content"] if s["revision"] else None
                s["schema"] = definition["schema"]
                s["template"] = definition["template"]
                s["stale"] = bool(s["revision"] and s["state"] in ("locked", "ready", "running"))
                stages.append(s)
            p["stages"] = stages
            access = db.execute("SELECT * FROM source_access WHERE project_id=?", (project_id,)).fetchone()
            p["source_access"] = dict(access) if access else None
            p["status"] = (p["control"] if p["control"] != "running" else
                "completed" if all(s["state"] == "accepted" for s in stages) else
                "awaiting_user" if any(s["state"] == "awaiting_review" for s in stages)
                or (access and access["state"] == "login_required" and stages[0]["state"] == "ready") else "active")
            p["assets"] = [self._asset_dict(r) for r in db.execute("SELECT * FROM assets WHERE project_id=? ORDER BY created_at", (project_id,))]
            p["workspace"] = str(self.root / "projects" / project_id / "workspace")
            binding = self._binding(db, project_id)
            p["host_binding"] = self._public_binding(binding)
            last = db.execute("SELECT * FROM continuations WHERE project_id=? ORDER BY rowid DESC LIMIT 1", (project_id,)).fetchone()
            p["continuation"] = dict(last) if last else None
            p["scene_materials"] = self._material_plan(db, project_id)
            p["pending_mode_change"] = self._pending_mode_change(db, project_id)
            return p

    def _pending_mode_change(self, db, project_id):
        row = db.execute(
            "SELECT id, project_id, from_mode, target_mode, base_version, reason, created_at "
            "FROM mode_change_requests WHERE project_id=? AND state='pending' "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "request_id": row["id"],
            "project_id": row["project_id"],
            "current_mode": row["from_mode"],
            "target_mode": row["target_mode"],
            "base_version": row["base_version"],
            "reason": row["reason"],
            "created_at": row["created_at"],
        }

    def _material_plan(self, db, project_id, verify=False):
        shots = self._stage(db, project_id, "shot_script")
        material = self._stage(db, project_id, "material_preparation")
        if not shots["revision"]:
            return {"reusable_materials": [], "pending_scene_ids": []}
        current = self._revision(db, shots["revision"])["content"].get("scenes", [])
        previous, mapping = {}, {}
        if material["revision"]:
            old = self._revision(db, material["revision"])
            old_shots = old["inputs"].get("shot_script")
            context_matches = old["inputs"].get("brief_sha256") == hashlib.sha256(self._project(db, project_id)["brief"].encode()).hexdigest()
            for name, revision in old["inputs"].items():
                if name not in ("brief_sha256", "shot_script"):
                    context_matches = context_matches and self._stage(db, project_id, name)["accepted_revision"] == revision
            if old_shots and context_matches:
                previous = {s["id"]: s for s in self._revision(db, old_shots)["content"].get("scenes", [])}
                mapping = {m["scene_id"]: m for m in old["content"].get("materials", [])}
        reusable = []
        for scene in current:
            if previous.get(scene["id"]) == scene and scene["id"] in mapping:
                try:
                    self._asset(db, project_id, mapping[scene["id"]]["asset_id"], verify=verify)
                    reusable.append(mapping[scene["id"]])
                except DomainError:
                    pass
        return {"reusable_materials": reusable,
                "pending_scene_ids": [s["id"] for s in current if s["id"] not in {m["scene_id"] for m in reusable}]}

    def next_action(self, project_id):
        p = self.project(project_id)
        base = {"project_id": project_id, "mode": p["mode"]}
        if p["control"] != "running":
            return {**base, "next_action": p["control"]}
        if p.get("pending_mode_change"):
            return {
                **base,
                "next_action": "confirm_mode_change",
                "pending_mode_change": p["pending_mode_change"],
                "guidance": "Wait for the user to click Switch or Keep on the project mode confirmation card before executing stages. If the card is no longer visible, reopen it with dvm_choose_review_mode(project_id, target_mode, reason).",
            }
        access = p["source_access"]
        if p["stages"][0]["state"] == "ready" and access and access["state"] != "ready":
            return {**base, "next_action": "await_login" if access["state"] == "login_required" else "inspect_source",
                    "source": p["source"], "source_access": access,
                    "guidance": "Run demovideo browser open for this project and attach the host browser tools to its returned CDP URL. "
                    "Use this visible recording-browser profile for product inspection and login, not the embedded workbench browser. "
                    "capture run reuses that private project profile. Inspect whether login is needed. "
                    "Report source access using source report. If login is required, ask the user to log in in that browser "
                    "and end the turn. On return verify access in the same session before reporting ready. "
                    "Do not collect passwords, MFA codes, cookies or profiles."}
        for stage in p["stages"]:
            state = stage["state"]
            if state == "accepted":
                continue
            return {**base, "next_action": {"ready": "execute", "running": "running", "awaiting_review": "review"}.get(state, "blocked"),
                    "stage": stage["id"], "revision": stage["revision"], "warning": stage["error"],
                    **({"source": p["source"], "source_access": access} if stage["id"] == "product_analysis" and access else {})}
        return {**base, "next_action": "completed"}

    def report_source_access(self, project_id, state, browser_ref, evidence):
        require(state in ("ready", "login_required"), "INVALID_INPUT", "Unknown source access state.")
        require(isinstance(browser_ref, str) and browser_ref.strip() and isinstance(evidence, str) and evidence.strip(),
                "INVALID_INPUT", "Visible browser reference and actual observation are required; never include credentials.")
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["control"] == "running", "PROJECT_STOPPED", "Project is paused or cancelled.")
            access = db.execute("SELECT * FROM source_access WHERE project_id=?", (project_id,)).fetchone()
            require(access is not None, "SOURCE_NOT_WEB", "This project does not require a web source access check.")
            require(self._stage(db, project_id, "product_analysis")["state"] == "ready", "STAGE_NOT_READY",
                    "Report source access before claiming product analysis.")
            db.execute("UPDATE source_access SET state=?,browser_ref=?,evidence=?,updated_at=? WHERE project_id=?",
                       (state, browser_ref, evidence, now(), project_id))
            self._event(db, project_id, "source_access_reported", {"state": state, "browser_ref": browser_ref, "evidence": evidence})
        return self.next_action(project_id)

    def _revision(self, db, revision):
        row = db.execute("SELECT * FROM revisions WHERE id=?", (revision,)).fetchone()
        require(row is not None, "NOT_FOUND", "Revision not found.")
        result = dict(row)
        result["content"] = json.loads(result["content"])
        result["inputs"] = json.loads(result["inputs"])
        return result

    def revision(self, project_id, revision):
        with self.connect() as db:
            result = self._revision(db, revision)
            require(result["project_id"] == project_id, "NOT_FOUND", "Revision not found in project.")
            return result

    def claim(self, project_id, stage, lease_seconds=1800):
        require(30 <= lease_seconds <= 86400, "INVALID_INPUT", "Lease must be between 30 and 86400 seconds.")
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["control"] == "running", "PROJECT_STOPPED", "Project is paused or cancelled.")
            require(
                self._pending_mode_change(db, project_id) is None,
                "MODE_CHANGE_PENDING",
                "A project mode change confirmation is pending; wait for the user to confirm or keep the current mode before executing. If the card was lost, reopen it with dvm_choose_review_mode.",
            )
            self._refresh(db, project_id)
            s = self._stage(db, project_id, stage)
            require(s["state"] == "ready", "STAGE_NOT_READY", "Stage cannot be claimed.", {"state": s["state"]})
            if stage == "product_analysis":
                access = db.execute("SELECT state FROM source_access WHERE project_id=?", (project_id,)).fetchone()
                require(not access or access["state"] == "ready", "SOURCE_NOT_READY",
                        "Inspect the product in a user-visible browser and resolve required login before analysis.")
            inputs = self._inputs(db, project_id, stage)
            execution = uid("exec")
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?)",
                       (execution, project_id, stage, "running", dumps(inputs), None, now()))
            db.execute("UPDATE stages SET state='running',execution_id=?,lease_until=?,input_signature=?,error=CASE WHEN error LIKE 'Requested change:%' THEN error ELSE NULL END WHERE project_id=? AND id=?",
                       (execution, time.time() + lease_seconds, dumps(inputs), project_id, stage))
            self._event(db, project_id, "stage_claimed", {"stage": stage, "execution_id": execution})
            artifacts = {key: self._revision(db, value)["content"] for key, value in inputs.items() if key != "brief_sha256"}
            previous = self._revision(db, s["revision"])["content"] if s["revision"] else None
            material_plan = self._material_plan(db, project_id, verify=True) if stage == "material_preparation" else None
        work = self.root / "projects" / project_id / "attempts" / execution
        work.mkdir(parents=True, exist_ok=True)
        return {"execution_id": execution, "stage": stage, "inputs": inputs, "artifacts": artifacts,
                "brief": p["brief"], "source": p["source"], "output_directory": str(work),
                "previous_output": previous, "requested_change": s["error"],
                "material_plan": material_plan,
                "guidance": guidance(stage, p["workflow_version"]), "output_schema": stage_def(stage, p["workflow_version"])["schema"],
                "output_template": stage_def(stage, p["workflow_version"])["template"]}

    def execution(self, execution, action="heartbeat", message=""):
        require(action in ("heartbeat", "fail"), "INVALID_INPUT", "Unknown execution action.")
        with self.transaction() as db:
            a = db.execute("SELECT * FROM attempts WHERE id=?", (execution,)).fetchone()
            require(a is not None, "NOT_FOUND", "Execution not found.")
            self._refresh(db, a["project_id"])
            s = self._stage(db, a["project_id"], a["stage_id"])
            require(s["execution_id"] == execution and s["state"] == "running", "STALE_EXECUTION", "Execution no longer owns this stage.")
            if action == "heartbeat":
                db.execute("UPDATE stages SET lease_until=? WHERE execution_id=?", (time.time() + 1800, execution))
            else:
                db.execute("UPDATE stages SET state='ready',execution_id=NULL,error=? WHERE execution_id=?", (message, execution))
                db.execute("UPDATE attempts SET state='failed' WHERE id=?", (execution,))
                self._event(db, a["project_id"], "execution_failed", {"stage": a["stage_id"], "message": message})
        return {"execution_id": execution, "action": action}

    def recover(self, project_id, stage, reason):
        require(isinstance(reason, str) and reason.strip(), "INVALID_INPUT", "Recovery requires an explanation after checking external side effects.")
        with self.transaction() as db:
            s = self._stage(db, project_id, stage)
            require(s["state"] == "running", "STAGE_NOT_RUNNING", "Only a running execution needs recovery.")
            db.execute("UPDATE attempts SET state='interrupted' WHERE id=?", (s["execution_id"],))
            db.execute("UPDATE stages SET state='ready',execution_id=NULL,lease_until=NULL,error=? WHERE project_id=? AND id=?",
                       ("Recovered after inspection: " + reason, project_id, stage))
            self._event(db, project_id, "execution_recovered", {"stage": stage, "reason": reason})
        return self.next_action(project_id)

    def _validate_content(self, db, project_id, stage, content, draft=False):
        workflow_version = self._project(db, project_id)["workflow_version"]
        validate(content, stage_def(stage, workflow_version)["schema"], draft=draft)
        if draft:
            return
        if stage == "feature_selection" or (stage == "product_analysis" and workflow_version == 2):
            selected = content["selected_ids"]
            require(len(selected) == len(set(selected)) and set(selected) <= {f["id"] for f in content["features"]},
                    "INVALID_ARTIFACT", "Selected IDs must reference unique catalog features.")
        if stage == "story_design":
            selection = self._stage(db, project_id, "feature_selection" if workflow_version == 1 else "product_analysis")
            if self._revision(db, selection["accepted_revision"])["content"]["presentation_mode"] == "scenario":
                require(content.get("selected_scenario_id") in {v["id"] for v in content.get("scenarios", [])},
                        "INVALID_ARTIFACT", "Scenario mode requires a selected scenario.")
        if stage == "shot_script":
            require(sum(s["duration_seconds"] for s in content["scenes"]) <= 300.01, "INVALID_ARTIFACT", "Storyboard exceeds 300 seconds.")
        if stage == "material_preparation":
            shots = self._stage(db, project_id, "shot_script")
            scene_ids = {s["id"] for s in self._revision(db, shots["accepted_revision"])["content"]["scenes"]}
            require({m["scene_id"] for m in content["materials"]} == scene_ids, "INVALID_ARTIFACT", "Every current scene needs a material; unknown scene IDs are rejected.")
            for m in content["materials"]:
                a = self._asset(db, project_id, m["asset_id"], verify=True)
                require(a["kind"] in ("video", "image"), "INVALID_ARTIFACT", "Scene material must be an image or video.")
            for asset_id in content.get("source_asset_ids", []):
                self._asset(db, project_id, asset_id, verify=True)
        if stage == "video_production":
            a = self._asset(db, project_id, content["video_asset_id"], verify=True)
            require(a["kind"] == "video" and a["metadata"].get("verified_media") is True,
                    "INVALID_ARTIFACT", "Final video must be verified through media inspect or video render.")
            sources = [self._asset(db, project_id, asset_id, verify=True) for asset_id in content["source_asset_ids"]]
            require(any(source["kind"] == "source" for source in sources), "INVALID_ARTIFACT",
                    "Delivery requires at least one editable source or recipe asset.")

    def _save_revision(self, db, project_id, stage, content, inputs, author):
        revision = uid("rev")
        db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?)",
                   (revision, project_id, stage, dumps(content), dumps(inputs), author, now()))
        return revision

    def submit(self, execution, content):
        with self.transaction() as db:
            a = db.execute("SELECT * FROM attempts WHERE id=?", (execution,)).fetchone()
            require(a is not None, "NOT_FOUND", "Execution not found.")
            if a["state"] == "succeeded":
                old = self._revision(db, a["output_revision"])
                require(old["content"] == content, "IDEMPOTENCY_CONFLICT", "Execution already submitted different content.")
                return {"revision": a["output_revision"], "reused": True}
            project_id, stage = a["project_id"], a["stage_id"]
            p = self._project(db, project_id)
            require(p["control"] == "running", "PROJECT_STOPPED", "Project is paused or cancelled.")
            s = self._stage(db, project_id, stage)
            require(s["state"] == "running" and s["execution_id"] == execution and s["lease_until"] >= time.time(),
                    "STALE_EXECUTION", "Execution lease expired or was superseded.")
            inputs = self._inputs(db, project_id, stage)
            require(dumps(inputs) == a["inputs"], "INPUT_STALE", "Inputs changed during execution.")
            self._validate_content(db, project_id, stage, content)
            if stage == "shot_script" and s["error"] and s["error"].startswith("Requested change: {"):
                change = json.loads(s["error"].removeprefix("Requested change: "))
                if change.get("scope") == "scene":
                    before = self._revision(db, s["revision"])["content"]
                    old_scenes = {v["id"]: v for v in before["scenes"]}
                    new_scenes = {v["id"]: v for v in content["scenes"]}
                    require(list(old_scenes) == list(new_scenes) and all(new_scenes[k] == v for k, v in old_scenes.items() if k != change["scene_id"]),
                            "CHANGE_SCOPE_CONFLICT", "A single-scene revision must preserve all other scenes and their order.")
            revision = self._save_revision(db, project_id, stage, content, inputs, "agent")
            auto = p["mode"] == "automatic" or stage == "video_production"
            db.execute("UPDATE stages SET state=?,revision=?,accepted_revision=?,execution_id=NULL,lease_until=NULL,error=NULL WHERE project_id=? AND id=?",
                       ("accepted" if auto else "awaiting_review", revision, revision if auto else None, project_id, stage))
            db.execute("UPDATE attempts SET state='succeeded',output_revision=? WHERE id=?", (revision, execution))
            if auto:
                actor = "delivery_policy" if stage == "video_production" else "project_policy"
                db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?)", (uid("approval"), project_id, stage, revision, actor, now()))
            self._refresh(db, project_id)
            self._event(db, project_id, "stage_submitted", {"stage": stage, "revision": revision, "auto_adopted": auto})
        return {"revision": revision, "next": self.next_action(project_id)}

    def finalize_deliveries(self):
        """Adopt already validated final outputs from the old final-review policy."""
        with self.connect() as db:
            pending = [r["project_id"] for r in db.execute(
                "SELECT project_id FROM stages WHERE id='video_production' AND state='awaiting_review'")]
        adopted, skipped = [], []
        for project_id in pending:
            try:
                with self.transaction() as db:
                    p = self._project(db, project_id)
                    s = self._stage(db, project_id, "video_production")
                    if p["control"] == "cancelled" or s["state"] != "awaiting_review":
                        continue
                    r = self._revision(db, s["revision"])
                    require(r["inputs"] == self._inputs(db, project_id, "video_production"), "INPUT_STALE", "Video inputs changed.")
                    self._validate_content(db, project_id, "video_production", r["content"])
                    db.execute("UPDATE stages SET state='accepted',accepted_revision=revision WHERE project_id=? AND id='video_production'", (project_id,))
                    db.execute("INSERT OR IGNORE INTO approvals VALUES(?,?,?,?,?,?)",
                        (uid("approval"), project_id, "video_production", s["revision"], "delivery_policy", now()))
                    self._event(db, project_id, "video_delivered", {"revision": s["revision"], "policy": "no_final_confirmation"})
                adopted.append(project_id)
            except DomainError as exc:
                skipped.append({"project_id": project_id, "code": exc.code})
        return {"adopted": adopted, "skipped": skipped}

    def edit(self, project_id, stage, base_revision, content, author="user"):
        with self.transaction() as db:
            self._project(db, project_id)
            s = self._stage(db, project_id, stage)
            require(s["revision"] == base_revision and base_revision is not None, "REVISION_CONFLICT", "Reload the current revision before editing.")
            require(s["state"] in ("accepted", "awaiting_review"), "STAGE_NOT_EDITABLE", "This stage has no editable current result.")
            inputs = self._inputs(db, project_id, stage)
            self._validate_content(db, project_id, stage, content, draft=True)
            revision = self._save_revision(db, project_id, stage, content, inputs, author)
            affected = self._invalidate_after(db, project_id, stage)
            db.execute("UPDATE stages SET state='awaiting_review',revision=?,accepted_revision=NULL WHERE project_id=? AND id=?",
                       (revision, project_id, stage))
            self._event(db, project_id, "artifact_edited", {"stage": stage, "revision": revision, "author": author})
        return {"revision": revision, "invalidated_stages": affected}

    def confirm(self, project_id, stage, revision, content=None, *, binding_id=None,
                continue_in_host=False, request_id=None):
        fingerprint = hashlib.sha256(json.dumps([project_id, stage, revision, content, binding_id],
            sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        reused = False
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["control"] != "cancelled", "PROJECT_STOPPED", "Project is cancelled.")
            s = self._stage(db, project_id, stage)
            binding = self._binding(db, project_id)
            if continue_in_host:
                require(binding_id == (binding["id"] if binding else None), "BINDING_CHANGED",
                        "The target conversation changed. Reload before confirming.")
            if request_id:
                previous = db.execute("SELECT * FROM review_requests WHERE id=?", (request_id,)).fetchone()
                if previous:
                    require(previous["fingerprint"] == fingerprint, "IDEMPOTENCY_CONFLICT", "Confirmation request changed.")
                    require(s["revision"] == previous["revision"] and s["accepted_revision"] == previous["revision"],
                            "REVIEW_SUPERSEDED", "The confirmed result has since changed.")
                    delivery = self._delivery(db, previous["continuation_id"])
                    return {"revision": previous["revision"], "reused": True, "delivery": delivery}
            require(revision and s["revision"] == revision, "REVIEW_SUPERSEDED", "This review is no longer current.")
            require(s["state"] in ("accepted", "awaiting_review"), "STAGE_NOT_REVIEWABLE", "Stage is not awaiting review.")
            r = self._revision(db, revision)
            require(r["inputs"] == self._inputs(db, project_id, stage), "INPUT_STALE", "Review inputs changed.")
            accepted_content = r["content"] if content is None else content
            self._validate_content(db, project_id, stage, accepted_content)
            if accepted_content != r["content"]:
                revision = self._save_revision(db, project_id, stage, accepted_content, r["inputs"], "workbench_user")
                self._invalidate_after(db, project_id, stage)
                self._event(db, project_id, "artifact_edited", {"stage": stage, "revision": revision, "author": "workbench_user"})
            elif s["state"] == "accepted" and s["accepted_revision"] == revision:
                reused = True
            if not reused:
                db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?)", (uid("approval"), project_id, stage, revision, "workbench_user", now()))
            db.execute("UPDATE stages SET state='accepted',revision=?,accepted_revision=? WHERE project_id=? AND id=?", (revision, revision, project_id, stage))
            self._refresh(db, project_id)
            if not reused:
                self._event(db, project_id, "stage_confirmed", {"stage": stage, "revision": revision})
            continuation = None
            ready = db.execute("SELECT id FROM stages WHERE project_id=? AND state='ready' ORDER BY ordinal LIMIT 1", (project_id,)).fetchone()
            if continue_in_host and binding and ready and p["control"] == "running":
                continuation = self._queue_continuation(db, project_id, stage, revision, binding["id"])
            if request_id:
                db.execute("INSERT INTO review_requests VALUES(?,?,?,?,?,?)",
                    (request_id, project_id, stage, fingerprint, revision, continuation))
            delivery = self._delivery(db, continuation)
        return {"revision": revision, "reused": reused, "next": self.next_action(project_id), "delivery": delivery}

    def _binding(self, db, project_id):
        row = db.execute("SELECT * FROM host_bindings WHERE project_id=? AND active=1", (project_id,)).fetchone()
        if not row:
            return None
        value = dict(row)
        value["context"] = json.loads(value["context"])
        return value

    @staticmethod
    def _public_binding(binding):
        return {key: binding[key] for key in ("id", "client", "thread_id", "host_id", "created_at")} if binding else None

    def bind_host(self, project_id, client, thread_id, host_id, context):
        require(client and thread_id and host_id and isinstance(context, dict), "INVALID_INPUT", "Client and conversation context are required.")
        with self.transaction() as db:
            self._project(db, project_id)
            previous = self._binding(db, project_id)
            if previous and all(previous[k] == v for k, v in (("client", client), ("thread_id", thread_id), ("host_id", host_id), ("context", context))):
                return self._public_binding(previous)
            db.execute("UPDATE host_bindings SET active=0 WHERE project_id=?", (project_id,))
            db.execute("UPDATE continuations SET state='superseded',error='Conversation binding changed.' WHERE project_id=? AND state IN ('pending','failed')", (project_id,))
            binding_id = uid("binding")
            db.execute("INSERT INTO host_bindings VALUES(?,?,?,?,?,?,?,?)", (binding_id, project_id, client, thread_id, host_id, dumps(context), 1, now()))
            binding = self._binding(db, project_id)
            self._event(db, project_id, "host_bound", self._public_binding(binding))
        return self._public_binding(binding)

    def unbind_host(self, project_id):
        with self.transaction() as db:
            self._project(db, project_id)
            db.execute("UPDATE host_bindings SET active=0 WHERE project_id=?", (project_id,))
            db.execute("UPDATE continuations SET state='superseded',error='Conversation unbound.' WHERE project_id=? AND state IN ('pending','failed')", (project_id,))
            self._event(db, project_id, "host_unbound", {})

    def _queue_continuation(self, db, project_id, stage, revision, binding_id, kind="confirm"):
        old = db.execute("SELECT id FROM continuations WHERE project_id=? AND revision=? AND binding_id=?", (project_id, revision, binding_id)).fetchone()
        if old:
            return old["id"]
        key = uid("continue")
        db.execute("INSERT INTO continuations VALUES(?,?,?,?,?,?,?,?)", (key, project_id, stage, revision, binding_id, "pending", None, now()))
        db.execute("INSERT INTO continuation_intents VALUES(?,?)", (key, kind))
        self._event(db, project_id, "continuation_queued", {"id": key, "revision": revision, "binding_id": binding_id})
        return key

    def _delivery(self, db, key):
        if not key:
            return None
        row = db.execute("SELECT * FROM continuations WHERE id=?", (key,)).fetchone()
        return dict(row) if row else None

    def continuation(self, key):
        with self.connect() as db:
            value = self._delivery(db, key)
            require(value is not None, "NOT_FOUND", "Continuation request not found.")
            return value

    def claim_continuation(self, key):
        with self.transaction() as db:
            value = self._delivery(db, key)
            require(value is not None, "NOT_FOUND", "Continuation request not found.")
            if value["state"] != "pending":
                return None
            binding = self._binding(db, value["project_id"])
            stage = self._stage(db, value["project_id"], value["stage_id"])
            p = self._project(db, value["project_id"])
            intent = db.execute("SELECT kind FROM continuation_intents WHERE id=?", (key,)).fetchone()
            changed = intent and intent["kind"] == "change"
            valid = (stage["revision"] == value["revision"] and stage["state"] == "ready") if changed else stage["accepted_revision"] == value["revision"]
            if not binding or binding["id"] != value["binding_id"] or not valid or p["control"] != "running":
                db.execute("UPDATE continuations SET state='superseded',error='Confirmation, binding or project state changed.' WHERE id=?", (key,))
                return None
            db.execute("UPDATE continuations SET state='dispatching' WHERE id=?", (key,))
            return {**value, "binding": binding, "kind": "change" if changed else "confirm"}

    def request_change(self, project_id, revision, feedback, scope="video", scene_id=None,
                       binding_id=None, request_id=None, *, continue_in_host=True):
        require(scope in ("video", "scene", "shots", "story"), "INVALID_INPUT", "Unknown change scope.")
        require(isinstance(feedback, str) and feedback.strip(), "INVALID_INPUT", "Describe the requested change.")
        require(request_id, "INVALID_INPUT", "Change request ID is required.")
        fingerprint = hashlib.sha256(dumps([project_id, revision, feedback, scope, scene_id, binding_id]).encode()).hexdigest()
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["control"] == "running", "PROJECT_STOPPED", "Project is paused or cancelled.")
            binding = self._binding(db, project_id)
            if continue_in_host:
                require(binding_id == (binding["id"] if binding else None), "BINDING_CHANGED", "Reload the target conversation binding.")
            prior = db.execute("SELECT * FROM change_requests WHERE id=?", (request_id,)).fetchone()
            if prior:
                require(prior["fingerprint"] == fingerprint, "IDEMPOTENCY_CONFLICT", "Change request changed.")
                return {"revision": prior["revision"], "delivery": self._delivery(db, prior["continuation_id"]), "reused": True}
            video = self._stage(db, project_id, "video_production")
            require(video["revision"] == revision and revision is not None, "REVISION_CONFLICT", "Reload the current video.")
            require(video["state"] in ("accepted", "awaiting_review"), "STAGE_NOT_EDITABLE", "Video is not reviewable.")
            target = {"video": "video_production", "scene": "shot_script", "shots": "shot_script", "story": "story_design"}[scope]
            s = self._stage(db, project_id, target)
            old = self._revision(db, s["revision"])
            if scope == "scene":
                require(scene_id in {v["id"] for v in old["content"]["scenes"]}, "INVALID_INPUT", "Unknown scene.")
            content_revision = self._save_revision(db, project_id, target, old["content"], old["inputs"], "change_request")
            change = dumps({"scope": scope, "scene_id": scene_id, "feedback": feedback,
                            "preserve_other_scenes": scope == "scene"})
            self._invalidate_after(db, project_id, target)
            db.execute("UPDATE stages SET state='ready',revision=?,accepted_revision=NULL,error=? WHERE project_id=? AND id=?",
                       (content_revision, "Requested change: " + change, project_id, target))
            key = self._queue_continuation(db, project_id, target, content_revision, binding["id"], "change") if (continue_in_host and binding) else None
            db.execute("INSERT INTO change_requests VALUES(?,?,?,?,?,?)", (request_id, project_id, fingerprint, target, content_revision, key))
            self._event(db, project_id, "scoped_change_requested", {"scope": scope, "scene_id": scene_id, "feedback": feedback})
            delivery = self._delivery(db, key)
        return {"revision": content_revision, "next": self.next_action(project_id), "delivery": delivery}

    def finish_continuation(self, key, state, error=None):
        require(state in ("sent", "failed", "unknown"), "INVALID_INPUT", "Invalid delivery state.")
        with self.transaction() as db:
            changed = db.execute("UPDATE continuations SET state=?,error=? WHERE id=? AND state='dispatching'", (state, error, key)).rowcount
            if not changed:
                return
            value = self._delivery(db, key)
            self._event(db, value["project_id"], "continuation_" + state, {"id": key, "error": error})

    def recover_continuations(self):
        with self.transaction() as db:
            db.execute("UPDATE continuations SET state='unknown',error='Workbench stopped during delivery; inspect the conversation before manually continuing.' WHERE state='dispatching'")
            return [r["id"] for r in db.execute("SELECT id FROM continuations WHERE state='pending'")]

    def regenerate(self, project_id, stage, revision, feedback):
        require(isinstance(feedback, str) and feedback.strip(), "INVALID_INPUT", "Describe the requested change.")
        with self.transaction() as db:
            s = self._stage(db, project_id, stage)
            require(s["revision"] == revision and revision is not None, "REVISION_CONFLICT", "Reload the current revision.")
            require(s["state"] in ("accepted", "awaiting_review"), "STAGE_NOT_EDITABLE", "Stage cannot be regenerated now.")
            self._inputs(db, project_id, stage)
            self._invalidate_after(db, project_id, stage)
            db.execute("UPDATE stages SET state='ready',accepted_revision=NULL,error=? WHERE project_id=? AND id=?",
                       ("Requested change: " + feedback, project_id, stage))
            self._event(db, project_id, "revision_requested", {"stage": stage, "feedback": feedback, "revision": revision})
        return self.next_action(project_id)

    def control(self, project_id, action):
        require(action in ("pause", "resume", "cancel"), "INVALID_INPUT", "Unknown control action.")
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["control"] != "cancelled", "PROJECT_STOPPED", "Cancelled projects cannot resume.")
            db.execute("UPDATE projects SET control=? WHERE id=?", ({"pause": "paused", "resume": "running", "cancel": "cancelled"}[action], project_id))
            if action == "cancel":
                db.execute("UPDATE attempts SET state='cancelled' WHERE project_id=? AND state='running'", (project_id,))
                db.execute("UPDATE stages SET state='ready',execution_id=NULL WHERE project_id=? AND state='running'", (project_id,))
                db.execute("UPDATE mode_change_requests SET state='superseded',consumed_at=? WHERE project_id=? AND state='pending'", (now(), project_id))
            self._event(db, project_id, "project_" + action, {})
        return self.next_action(project_id)

    def request_project_mode_change(self, project_id, target_mode, reason=""):
        require(target_mode in ("interactive", "automatic"), "INVALID_INPUT", "Valid review mode required.")
        reason_text = str(reason or "").strip()
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["control"] != "cancelled", "PROJECT_STOPPED", "Cancelled projects cannot change mode.")
            require(p["mode"] != target_mode, "INVALID_INPUT", f"Project is already in '{target_mode}' mode.")
            ts = now()
            db.execute(
                "UPDATE mode_change_requests SET state='superseded',consumed_at=? WHERE project_id=? AND state='pending'",
                (ts, project_id),
            )
            request_id = "mcr_" + uuid.uuid4().hex[:16]
            db.execute(
                "INSERT INTO mode_change_requests VALUES(?,?,?,?,?,?,?,?,?)",
                (request_id, project_id, p["mode"], target_mode, p["version"], "pending", reason_text, ts, None),
            )
            self._event(db, project_id, "project_mode_change_requested", {
                "request_id": request_id,
                "from_mode": p["mode"],
                "target_mode": target_mode,
                "base_version": p["version"],
                "reason": reason_text,
            })
            return {
                "request_id": request_id,
                "project_id": project_id,
                "project_name": p["name"],
                "from_mode": p["mode"],
                "target_mode": target_mode,
                "base_version": p["version"],
                "reason": reason_text,
            }

    def confirm_project_mode_change(self, project_id, request_id, target_mode, base_version, decision="switch"):
        require(isinstance(request_id, str) and request_id.strip(), "INVALID_INPUT", "Mode change request_id is required.")
        require(target_mode in ("interactive", "automatic"), "INVALID_INPUT", "Valid review mode required.")
        require(decision in ("switch", "keep"), "INVALID_INPUT", "Decision must be 'switch' or 'keep'.")
        with self.transaction() as db:
            req = db.execute("SELECT * FROM mode_change_requests WHERE id=?", (request_id,)).fetchone()
            require(req is not None, "NOT_FOUND", "Mode change request not found.")
            require(req["project_id"] == project_id, "INVALID_INPUT", "Mode change request does not belong to this project.")
            require(req["target_mode"] == target_mode, "INVALID_INPUT", "Target mode does not match the confirmation card.")
            require(req["base_version"] == base_version, "REVISION_CONFLICT", "Mode change card version mismatch.")
            require(req["state"] == "pending", "REQUEST_ALREADY_USED", "This mode change card has already been used or expired.")
            p = self._project(db, project_id)
            require(p["control"] != "cancelled", "PROJECT_STOPPED", "Cancelled projects cannot change mode.")
            require(p["version"] == base_version, "REVISION_CONFLICT", "Project settings changed; reopen the mode switch card.")
            require(p["mode"] == req["from_mode"], "REVISION_CONFLICT", "Project mode has already changed.")
            ts = now()
            if decision == "keep":
                db.execute("UPDATE mode_change_requests SET state='kept',consumed_at=? WHERE id=?", (ts, request_id))
                db.execute(
                    "UPDATE mode_change_requests SET state='superseded',consumed_at=? WHERE project_id=? AND state='pending' AND id!=?",
                    (ts, project_id, request_id),
                )
                self._event(db, project_id, "project_mode_kept", {
                    "request_id": request_id,
                    "mode": p["mode"],
                    "rejected_target_mode": target_mode,
                    "version": p["version"],
                })
                final_mode = p["mode"]
                final_version = p["version"]
            else:
                final_version = p["version"] + 1
                final_mode = target_mode
                db.execute("UPDATE projects SET mode=?,version=? WHERE id=?", (target_mode, final_version, project_id))
                db.execute("UPDATE mode_change_requests SET state='confirmed',consumed_at=? WHERE id=?", (ts, request_id))
                db.execute(
                    "UPDATE mode_change_requests SET state='superseded',consumed_at=? WHERE project_id=? AND state='pending' AND id!=?",
                    (ts, project_id, request_id),
                )
                self._event(db, project_id, "project_mode_changed", {
                    "request_id": request_id,
                    "from_mode": p["mode"],
                    "to_mode": target_mode,
                    "version": final_version,
                })
        return {
            "project_id": project_id,
            "decision": decision,
            "mode": final_mode,
            "previous_mode": req["from_mode"],
            "version": final_version,
            "request_id": request_id,
            "next": self.next_action(project_id),
        }

    def update_project(self, project_id, base_version, brief, mode):
        require(isinstance(brief, str) and brief.strip() and mode in ("interactive", "automatic"), "INVALID_INPUT", "Valid brief and review mode required.")
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["version"] == base_version, "REVISION_CONFLICT", "Project settings changed; reload.")
            require(
                mode == p["mode"],
                "MODE_CHANGE_REQUIRES_CONFIRMATION",
                "Project review mode cannot be changed directly via update_project. Open the project mode switch card so the user can confirm.",
            )
            changed = brief != p["brief"]
            db.execute("UPDATE projects SET brief=?,version=? WHERE id=?", (brief, p["version"] + 1, project_id))
            if changed:
                db.execute("UPDATE attempts SET state='superseded' WHERE project_id=? AND state='running'", (project_id,))
                db.execute("UPDATE stages SET state=CASE WHEN ordinal=0 THEN 'ready' ELSE 'locked' END,accepted_revision=NULL,execution_id=NULL WHERE project_id=?", (project_id,))
            self._event(db, project_id, "project_updated", {"brief_changed": changed, "mode": p["mode"]})
        return self.next_action(project_id)

    def events(self, project_id, after=0):
        with self.connect() as db:
            self._project(db, project_id)
            return [{**dict(r), "data": json.loads(r["data"])} for r in db.execute(
                "SELECT * FROM events WHERE project_id=? AND seq>? ORDER BY seq LIMIT 200", (project_id, after))]

    def _asset_dict(self, row):
        a = dict(row)
        a["metadata"] = json.loads(a["metadata"])
        return a

    def _asset(self, db, project_id, asset_id, verify=False):
        row = db.execute("SELECT * FROM assets WHERE id=? AND project_id=?", (asset_id, project_id)).fetchone()
        require(row is not None, "NOT_FOUND", "Asset not found in this project.")
        a = self._asset_dict(row)
        path = (self.root / a["path"]).resolve()
        require(path.is_relative_to(self.root / "projects" / project_id) and path.is_file(), "ASSET_MISSING", "Managed asset is missing or unsafe.")
        if verify:
            require(path.stat().st_size == a["size"] and digest(path) == a["sha256"], "ASSET_CORRUPT", "Managed asset was changed.")
        a["absolute_path"] = str(path)
        return a

    def asset(self, project_id, asset_id, verify=False):
        with self.connect() as db:
            return self._asset(db, project_id, asset_id, verify)

    def register_asset(self, project_id, path, kind, label="", metadata=None):
        require(kind in ("video", "image", "audio", "source", "report"), "INVALID_INPUT", "Unknown asset kind.")
        source = Path(path).resolve()
        require(source.is_file(), "NOT_FOUND", "Asset file does not exist.")
        require(source.stat().st_size > 0, "INVALID_INPUT", "Empty assets cannot be registered.")
        with self.connect() as db:
            self._project(db, project_id)
        asset_id = uid("asset")
        directory = self.root / "projects" / project_id / "assets" / asset_id
        directory.mkdir(parents=True)
        target = directory / ("content" + source.suffix.lower()[:16])
        temporary = directory / "pending"
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
        with self.transaction() as db:
            db.execute("INSERT INTO assets VALUES(?,?,?,?,?,?,?,?,?)", (asset_id, project_id, kind, label or source.name,
                target.relative_to(self.root).as_posix(), digest(target), target.stat().st_size, dumps(metadata or {}), now()))
            self._event(db, project_id, "asset_registered", {"asset_id": asset_id, "kind": kind})
        return self.asset(project_id, asset_id)

    def create_job(self, project_id, kind):
        job_id = uid("job")
        with self.transaction() as db:
            p = self._project(db, project_id)
            require(p["control"] == "running", "PROJECT_STOPPED", "Project is paused or cancelled.")
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?)", (job_id, project_id, kind, "running", None, None, now()))
        path = self.root / "projects" / project_id / "jobs" / job_id
        path.mkdir(parents=True)
        return job_id, path

    def finish_job(self, job_id, result=None, error=None):
        with self.transaction() as db:
            db.execute("UPDATE jobs SET state=?,result=?,error=? WHERE id=?",
                       ("failed" if error else "succeeded", dumps(result) if result else None, str(error) if error else None, job_id))

    def job(self, job_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            require(row is not None, "NOT_FOUND", "Job not found.")
            result = dict(row)
            result["result"] = json.loads(result["result"]) if result["result"] else None
            return result
