"""Resolve chapter positions from delivered timing, never storyboard budgets."""
import json
import math


def chapters(project, data, duration=None):
    stages = {s['id']: s for s in project['stages']}
    scenes = {s['id']: s for s in (stages.get('shot_script', {}).get('content') or {}).get('scenes', [])}
    materials = (stages.get('material_preparation', {}).get('content') or {}).get('materials', [])
    mapping = {}
    for item in materials:
        mapping.setdefault(item['asset_id'], set()).add(item['scene_id'])
    if not isinstance(data, dict):
        return []
    rows = data.get('scene_chapters', data.get('clips', []))
    if not isinstance(rows, list) or not rows or len(rows) > 1000:
        return []
    result, offset = [], 0.0
    for item in rows:
        if not isinstance(item, dict):
            return []
        start = item.get('start_seconds', item.get('output_start', offset))
        length = item.get('duration_seconds', item.get('output_duration', item.get('duration')))
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (start, length)):
            return []
        if start < 0 or length <= 0 or start < offset - 0.001 or (duration is not None and start + length > duration + 0.1):
            return []
        ids = mapping.get(item.get('asset_id'), set())
        scene_id = item.get('scene_id') or (next(iter(ids)) if len(ids) == 1 else None)
        if scene_id in scenes:
            result.append({'scene_id': scene_id, 'title': scenes[scene_id]['title'],
                           'start_seconds': start, 'duration_seconds': length})
        offset = start + length
    return result


def video_chapters(core, project):
    final = next((s['content'] for s in project['stages'] if s['id'] == 'video_production'), None)
    if not final:
        return []
    assets = {a['id']: a for a in project['assets']}
    video = assets.get(final.get('video_asset_id'), {})
    duration = video.get('metadata', {}).get('duration_seconds')
    for data in (final, video.get('metadata', {})):
        found = chapters(project, data, duration)
        if found:
            return found
    candidates = []
    ids = list(dict.fromkeys([*video.get('metadata', {}).get('source_asset_ids', []), *final.get('source_asset_ids', [])]))
    for asset_id in ids:
        asset = assets.get(asset_id)
        if not asset or asset['kind'] not in ('source', 'report') or asset['size'] > 2 * 1024 * 1024:
            continue
        path = core.root / asset['path']
        if path.suffix.lower() != '.json':
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            found = chapters(project, data, duration)
            if found:
                # Resolved output positions outrank unrendered clip recipes.
                exact = isinstance(data, dict) and any('output_start' in c for c in data.get('clips', []) if isinstance(c, dict))
                candidates.append((exact, found))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return max(candidates, key=lambda c: c[0])[1] if candidates else []
