"""Stage contracts adapted from DemoVideo's analysis/story/shot/material methods."""

from pathlib import Path

from .errors import require


def string(**kw):
    return {"type": "string", **kw}


def array(item, **kw):
    return {"type": "array", "items": item, **kw}


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required)}


TEXT = string(minLength=1)
ID = string(minLength=1, maxLength=100)
STRINGS = array(string())
FEATURE = obj({"id": ID, "title": TEXT, "description": string(), "evidence": STRINGS,
               "capture_status": string(), "limitations": STRINGS}, ("id", "title", "evidence"))
STEP = obj({"id": ID, "title": TEXT, "description": string()}, ("id", "title"))
SCENARIO = obj({"id": ID, "title": TEXT, "product_user": string(), "pain": string(),
                "story": TEXT, "outcome": string(), "steps": array(STEP, minItems=1)},
               ("id", "title", "story", "steps"))
DIRECTION = obj({key: string() for key in ("story_goal", "start_state", "end_state",
    "required_event", "focal_target", "motion_intent", "timing_note", "must_keep",
    "continuity_note", "evidence_type")})
RECORDING = obj({key: string() for key in ("input_text", "actions", "waits")})
SCENE = obj({"id": ID, "title": TEXT, "narration": string(), "caption": string(),
    "visual_description": TEXT, "duration_seconds": {"type": "number", "minimum": 1 / 24, "maximum": 300},
    "direction": DIRECTION, "recording_script": RECORDING,
    "is_dramatization": {"type": "boolean"}},
    ("id", "title", "visual_description", "duration_seconds"))
MATERIAL = obj({"scene_id": ID, "asset_id": ID, "source_start": {"type": "number", "minimum": 0},
    "notes": string()}, ("scene_id", "asset_id"))

LEGACY_STAGES = [
    {"id": "product_analysis", "title": "产品分析", "schema": obj({
        "product_name": TEXT, "summary": TEXT, "features": array(FEATURE, minItems=1),
        "capability_relations": array(obj({})), "limitations": STRINGS},
        ("product_name", "summary", "features")),
     "template": {"product_name": "", "summary": "", "features": [], "capability_relations": [], "limitations": []}},
    {"id": "feature_selection", "title": "功能与介绍方式", "schema": obj({
        "features": array(FEATURE, minItems=1), "selected_ids": array(ID, minItems=1),
        "presentation_mode": string(enum=["feature", "scenario"]),
        "selection_rationale": TEXT, "presentation_rationale": TEXT},
        ("features", "selected_ids", "presentation_mode", "selection_rationale", "presentation_rationale")),
     "template": {"features": [], "selected_ids": [], "presentation_mode": "feature",
                  "selection_rationale": "", "presentation_rationale": ""}},
    {"id": "story_design", "title": "故事与大纲", "schema": obj({
        "story_title": TEXT, "story": TEXT, "core_value": string(), "audiences": STRINGS,
        "communication_goal": string(), "outline": array(STEP, minItems=1),
        "scenarios": array(SCENARIO), "selected_scenario_id": string()}, ("story_title", "story", "outline")),
     "template": {"story_title": "", "story": "", "core_value": "", "audiences": [],
                  "communication_goal": "", "outline": [], "scenarios": [], "selected_scenario_id": ""}},
    {"id": "shot_script", "title": "分镜脚本", "schema": obj({
        "title": TEXT, "audience": string(), "logline": string(),
        "scenes": array(SCENE, minItems=1)}, ("title", "scenes")),
     "template": {"title": "", "audience": "", "logline": "", "scenes": []}},
    {"id": "material_preparation", "title": "录制与素材", "schema": obj({
        "materials": array(MATERIAL, minItems=1), "report": TEXT, "source_asset_ids": array(ID)},
        ("materials", "report")),
     "template": {"materials": [], "report": "", "source_asset_ids": []}},
    {"id": "video_production", "title": "视频制作与交付", "schema": obj({
        "video_asset_id": ID, "source_asset_ids": array(ID, minItems=1),
        "rebuild_instructions": TEXT, "notes": string(),
        "scene_chapters": array(obj({"scene_id": ID, "start_seconds": {"type": "number", "minimum": 0},
            "duration_seconds": {"type": "number", "minimum": 0.001}}, ("scene_id", "start_seconds", "duration_seconds")))},
        ("video_asset_id", "source_asset_ids", "rebuild_instructions")),
     "template": {"video_asset_id": "", "source_asset_ids": [], "rebuild_instructions": "", "notes": ""}},
]
COMBINED_ANALYSIS = {"id": "product_analysis", "title": "产品分析与制作方向", "schema": obj({
    **LEGACY_STAGES[0]["schema"]["properties"],
    **LEGACY_STAGES[1]["schema"]["properties"],
    "product_users": array(TEXT, minItems=1), "audiences": array(TEXT, minItems=1),
    "communication_goal": TEXT},
    ("product_name", "summary", "features", "selected_ids", "presentation_mode",
     "selection_rationale", "presentation_rationale", "product_users", "audiences", "communication_goal")),
    "template": {**LEGACY_STAGES[0]["template"], **LEGACY_STAGES[1]["template"],
                 "product_users": [], "audiences": [], "communication_goal": ""}}
STAGES = [COMBINED_ANALYSIS, *LEGACY_STAGES[2:]]
WORKFLOW_VERSION = 2
WORKFLOWS = {1: LEGACY_STAGES, 2: STAGES}


def stage_def(stage, workflow_version=WORKFLOW_VERSION):
    require(workflow_version in WORKFLOWS, "WORKFLOW_VERSION_MISMATCH", "Unsupported workflow version.")
    definition = next((s for s in WORKFLOWS[workflow_version] if s["id"] == stage), None)
    require(definition is not None, "UNKNOWN_STAGE", "Unknown stage.", {"stage": stage})
    return definition


def guidance(stage, workflow_version=WORKFLOW_VERSION):
    stage_def(stage, workflow_version)
    name = "product_analysis_combined" if stage == "product_analysis" and workflow_version == 2 else stage
    return (Path(__file__).parent / "guidance" / (name + ".md")).read_text(encoding="utf-8")


def validate(value, schema, path="$", draft=False):
    kind = schema.get("type")
    valid = {"object": isinstance(value, dict), "array": isinstance(value, list),
             "string": isinstance(value, str), "boolean": isinstance(value, bool),
             "number": isinstance(value, (int, float)) and not isinstance(value, bool)}
    require(valid.get(kind, False), "INVALID_ARTIFACT", f"{path}: expected {kind}.")
    if kind == "object":
        if not draft:
            for key in schema.get("required", []):
                require(key in value, "INVALID_ARTIFACT", f"{path}.{key}: required.")
        for key, child in schema.get("properties", {}).items():
            if key in value:
                validate(value[key], child, f"{path}.{key}", draft)
    if kind == "array":
        if not draft:
            require(len(value) >= schema.get("minItems", 0), "INVALID_ARTIFACT", f"{path}: too few items.")
        ids = [v["id"] for v in value if isinstance(v, dict) and "id" in v]
        require(len(ids) == len(set(ids)), "INVALID_ARTIFACT", f"{path}: duplicate IDs.")
        for index, child in enumerate(value):
            validate(child, schema["items"], f"{path}[{index}]", draft)
    if kind == "string":
        if not draft:
            require(len(value.strip()) >= schema.get("minLength", 0), "INVALID_ARTIFACT", f"{path}: text required.")
        require(len(value) <= schema.get("maxLength", 100000), "INVALID_ARTIFACT", f"{path}: too long.")
    if kind == "number":
        import math
        require(math.isfinite(value) and schema.get("minimum", -1e12) <= value <= schema.get("maximum", 1e12),
                "INVALID_ARTIFACT", f"{path}: out of range.")
    if "enum" in schema:
        require(value in schema["enum"], "INVALID_ARTIFACT", f"{path}: invalid choice.")
