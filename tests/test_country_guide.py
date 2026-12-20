"""Country guide integration with offline article, provider and dataset fixtures."""
import sys
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_country import fixture, enrich_country_identity, validate_country_content, COUNTRY_RESPONSE_SCHEMA
from test_fact_evidence_lifecycle import generator_module, routes_module, module, load, config_import
from src.facts import country_guide, country_data
from src.facts.country_media_plan import country_photo_entries


class CountryGuideTests(unittest.IsolatedAsyncioTestCase):
    def test_country_schema_excludes_quizzes_and_checks_context_sources(self):
        schema = COUNTRY_RESPONSE_SCHEMA['properties']['country_profile']['properties']
        self.assertTrue({'knowledge_checks', 'curiosity_questions'}.isdisjoint(schema))
        article = fixture()
        article['country_profile']['context'] = [
            dict(topic='culture', title='Example', explanation='Text', source_ids=['missing'])]
        self.assertFalse(validate_country_content(article))

    async def test_single_generation_pins_identity_and_uses_dated_population(self):
        g = generator_module()
        g.COUNTRY_RESPONSE_SCHEMA = COUNTRY_RESPONSE_SCHEMA
        g.validate_country_content = validate_country_content
        g.enrich_country_identity = enrich_country_identity
        article = fixture()
        article['country_profile']['context'] = [
            dict(topic='food', title='Soba', explanation='Noodles', source_ids=['s1'])]
        for topic in ('tourism', 'practical', 'culture', 'relations'):
            article['country_profile']['context'].append(
                dict(topic=topic, title=topic.title(), explanation='Detail', source_ids=['s1']))
        data = {'indicators': {'population': [{'year': 2023, 'value': 100}]}, 'retrieved': '2025-01-01'}
        calls = AsyncMock(return_value=types.SimpleNamespace(parsed=article))
        g.genai.Client.return_value.aio.models.generate_content = calls
        with patch.dict(sys.modules, {'fact_test.country_guide': country_guide}), \
                patch.object(country_guide, 'country_data', AsyncMock(return_value=data)), \
                patch.object(country_guide, 'map_points', AsyncMock(return_value=[])), \
                patch.object(g.asyncio, 'sleep', AsyncMock()):
            result = await g.generate_daily_fact('country', country_code='JP')
        self.assertIn('Generate only Japan (JP)', calls.call_args_list[0].kwargs['contents'])
        calls.assert_awaited_once()
        profile = result['country_profile']
        self.assertEqual(profile['essentials']['population']['value'], 100)
        self.assertEqual(profile['guide']['version'], 2)
        self.assertEqual(len([e for e in country_photo_entries(profile) if e['kind']=='food']), 1)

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
        article['country_profile']['guide']['version'] = 2
        article['headline_fact'] = 'Different wording'
        self.assertEqual(repo.store_fact(article,'country'),key)
