import copy
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from demovideo_maker.chapters import chapters, video_chapters


class ChapterTests(unittest.TestCase):
    def setUp(self):
        self.project = {'stages': [
            {'id': 'shot_script', 'content': {'scenes': [
                {'id': 'a', 'title': 'First', 'duration_seconds': 99},
                {'id': 'b', 'title': 'Second', 'duration_seconds': 99}]}},
            {'id': 'material_preparation', 'content': {'materials': [
                {'scene_id': 'a', 'asset_id': 'v1'}, {'scene_id': 'b', 'asset_id': 'v2'}]}},
            {'id': 'video_production', 'content': {'video_asset_id': 'final', 'source_asset_ids': ['plan', 'resolved']}}],
            'assets': []}

    def test_cumulative_output_not_source_start_or_storyboard_budget(self):
        result = chapters(self.project, {'clips': [{'asset_id': 'v1', 'start': 20, 'duration': 2},
            {'asset_id': 'v2', 'start': 10, 'duration': 3}, {'asset_id': 'v1', 'duration': 1}]}, 6)
        self.assertEqual([c['start_seconds'] for c in result], [0, 2, 5])
        self.assertEqual([c['scene_id'] for c in result], ['a', 'b', 'a'])

    def test_resolved_positions_and_malformed_mappings(self):
        result = chapters(self.project, {'clips': [{'scene_id': 'b', 'output_start': 1.25, 'output_duration': 2}]}, 4)
        self.assertEqual(result[0]['start_seconds'], 1.25)
        for value in (float('nan'), -1, True, '2'):
            self.assertEqual(chapters(self.project, {'scene_chapters': [
                {'scene_id': 'a', 'start_seconds': value, 'duration_seconds': 1}]}, 4), [])
        self.assertEqual(chapters(self.project, {'clips': [{'scene_id': 'a', 'duration': 10}]}, 4), [])
        self.assertEqual(chapters(self.project, {'clips': [{'scene_id': 'a', 'nominal_duration_seconds': 10}]}), [])

    def test_shared_material_requires_explicit_scene_id(self):
        self.project['stages'][1]['content']['materials'][1]['asset_id'] = 'v1'
        self.assertEqual(chapters(self.project, {'clips': [{'asset_id': 'v1', 'duration': 1}]}), [])
        result = chapters(self.project, {'clips': [{'scene_id': 'b', 'asset_id': 'v1', 'duration': 1}]})
        self.assertEqual(result[0]['scene_id'], 'b')

    def test_existing_registered_resolved_timeline_and_explicit_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, data in [('plan', {'clips': [{'scene_id': 'a', 'duration': 2}, {'scene_id': 'b', 'duration': 2}]}),
                               ('resolved', {'clips': [{'scene_id': 'a', 'output_start': 0, 'output_duration': 1.96},
                                                       {'scene_id': 'b', 'output_start': 1.96, 'output_duration': 2}]})]:
                (root / (name + '.json')).write_text(json.dumps(data), encoding='utf-8')
                self.project['assets'].append({'id': name, 'kind': 'source', 'size': 1000, 'path': name + '.json'})
            self.project['assets'].append({'id': 'final', 'metadata': {'duration_seconds': 3.96}})
            self.assertEqual(video_chapters(SimpleNamespace(root=root), self.project)[1]['start_seconds'], 1.96)
            self.project['stages'][-1]['content']['scene_chapters'] = [
                {'scene_id': 'b', 'start_seconds': 0, 'duration_seconds': 3.96}]
            self.assertEqual(len(video_chapters(SimpleNamespace(root=root), self.project)), 1)
            replacement = copy.deepcopy(self.project)
            replacement['stages'][-1]['content'] = None
            self.assertEqual(video_chapters(SimpleNamespace(root=root), replacement), [])
