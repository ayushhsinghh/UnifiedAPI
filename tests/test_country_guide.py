"""Country guide integration with offline article, provider and dataset fixtures."""
import json
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_country import fixture, enrich_country_identity, validate_country_content, COUNTRY_RESPONSE_SCHEMA
from test_fact_evidence_lifecycle import generator_module, routes_module, module, load, config_import
from src.facts import country_guide, country_data
from src.facts.country_media_plan import country_photo_entries


def example(schema):
    if schema['type'] == 'OBJECT':
        return {key: ['s1'] if key == 'source_ids' else example(child)
                for key, child in schema['properties'].items()}
    if schema['type'] == 'ARRAY':
        return [example(schema['items']) for _ in range(schema.get('minItems', 1))]
    return schema.get('enum', ['Example'])[0]


def chapters():
    values = {key: example(schema) for key, schema in country_guide.GROUPS.items()}
    for index, season in enumerate(values['land']['seasons']):
        season['months'] = ','.join(str(month + index * 6) for month in range(1, 7))
    for row, layer in zip(values['land']['locations'], country_guide.LAYERS):
        row.update(name=layer, layer=layer)
    for index, item in enumerate(values['society']['food']):
        item['name'] = f'Dish {index}'
    for check, kind in zip(values['learning']['checks'], country_guide.CHECKS):
        check.update(question=kind + '?', kind=kind, distractors=['First', 'Second'])
    for link, category in zip(values['learning']['links'], ['food', 'economics', 'geography', 'history']):
        link.update(category=category, topic=category.title()+' in Japan')
    return values


class CountryGuideTests(unittest.IsolatedAsyncioTestCase):
    def test_invalid_months_sources_and_choices(self):
        groups = chapters()
        for key, group in groups.items():
            self.assertTrue(country_guide.valid_group(key, group, {'s1'}))
        groups['land']['seasons'][0]['months'] = '1,1'
        groups['society']['economy']['source_ids'] = ['missing']
        groups['learning']['checks'][0]['distractors'] = ['x', 'X']
        for key, group in groups.items():
            self.assertFalse(country_guide.valid_group(key, group, {'s1'}))

    async def test_generation_pins_identity_retries_chapter_and_uses_dated_population(self):
        g = generator_module()
        g.COUNTRY_RESPONSE_SCHEMA = COUNTRY_RESPONSE_SCHEMA
        g.validate_country_content = validate_country_content
        g.enrich_country_identity = enrich_country_identity
        chapters_data = chapters()
        data = {'indicators': {'population': [{'year': 2023, 'value': 100}]}, 'retrieved': '2025-01-01'}
        main = types.SimpleNamespace(parsed=fixture())
        calls = AsyncMock(side_effect=[main, types.SimpleNamespace(text='{}'),
                                       types.SimpleNamespace(text=json.dumps(chapters_data['society'])),
                                       types.SimpleNamespace(text=json.dumps(chapters_data['learning']))])
        g.genai.Client.return_value.aio.models.generate_content = calls
        fallback = g.openai.AsyncOpenAI.return_value.chat.completions.create = AsyncMock()
        fallback.return_value.choices = [Mock(message=Mock(content=json.dumps(chapters_data['land'])))]
        with patch.dict(sys.modules, {'fact_test.country_guide': country_guide}), \
                patch.object(country_guide, 'country_data', AsyncMock(return_value=data)), \
                patch.object(country_guide, 'map_points', AsyncMock(return_value=[])), \
                patch.object(g.asyncio, 'sleep', AsyncMock()):
            result = await g.generate_daily_fact('country', country_code='JP')
        self.assertIn('Generate only Japan (JP)', calls.call_args_list[0].kwargs['contents'])
        self.assertEqual(calls.await_count, 4)
        fallback.assert_awaited_once()
        profile = result['country_profile']
        self.assertEqual(profile['essentials']['population']['value'], 100)
        self.assertEqual(profile['guide']['version'], 1)
        self.assertEqual(len([e for e in country_photo_entries(profile) if e['kind']=='food']), 3)

    async def test_wrong_country_never_replaces_a_failed_request(self):
        routes = routes_module()
        routes.generate_daily_fact.return_value = None
        repo = module('repo', country_profile=Mock(return_value=None))
        with patch.dict(sys.modules, {'src.database.facts_repository': repo}):
            await routes.process_fact_generation_task('job', 'country', [], 'JP')
        routes.get_random_cached_fact.assert_not_called()
        self.assertEqual(routes.update_fact_job.call_args.args, ('job', 'failed'))

    async def test_saved_guide_is_reused(self):
        doc = {'full_response': enrich_country_identity(fixture()), 'content_hash': 'unique'}
        routes = routes_module()
        repo = module('repo', country_profile=Mock(return_value=doc))
        with patch.dict(sys.modules, {'src.database.facts_repository': repo}):
            await routes.process_fact_generation_task('job', 'country', [], 'JP')
        routes.generate_daily_fact.assert_not_awaited()
        self.assertTrue(routes.update_fact_job.call_args.kwargs['fact_data']['meta']['cached'])

    async def test_ignore_unrelated_or_missing_measurements(self):
        rows = [{'indicator': {'id': 'SP.POP.TOTL'}, 'countryiso3code': iso,
                 'date': '2021', 'value': value} for iso, value in [('JPN', None), ('IND', 10), ('JPN', -1), ('JPN', 12)]]
        with patch.object(country_data, 'read', AsyncMock(return_value=[{},rows])):
            stats = await country_data.indicators(None, 'JP')
        self.assertEqual(stats, {'population':[{'year':2021,'value':12}]})

    def test_same_country_reuses_hash_even_with_different_headline(self):
        collection = Mock()
        repo = load('country_guide_repository', 'src/database/facts_repository.py', {
            **config_import, 'pymongo.errors': module('errors', DuplicateKeyError=RuntimeError),
            'src.database.connection': module('connection', get_db=lambda:{'facts':collection})})
        article = fixture()
        article['country_profile']['guide'] = {'version':1}
        key = repo.store_fact(article,'country')
        article['headline_fact'] = 'Different wording'
        self.assertEqual(repo.store_fact(article,'country'),key)
