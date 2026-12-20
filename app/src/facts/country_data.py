"""Read-only, bounded public datasets. Only fixed provider hosts receive requests."""
import asyncio
import logging
import math
from datetime import date
from functools import lru_cache
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from .country import REGISTRY

logger = logging.getLogger(__name__)
INDICATORS = {
    'SP.POP.TOTL': 'population', 'NY.GDP.MKTP.KD.ZG': 'growth',
    'NV.AGR.TOTL.ZS': 'agriculture', 'NV.IND.TOTL.ZS': 'industry',
    'NV.SRV.TOTL.ZS': 'services', 'SP.URB.TOTL.IN.ZS': 'urban',
}
TRADE = 'https://comtradeapi.un.org'
MONTHS = 'JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split()


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


async def read(client, url, **params):
    try:
        response = await client.get(url, params=params)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        logger.info('Country dataset unavailable: %s', url.split('/')[2])
        return {}


async def indicators(client, code):
    url = f"https://api.worldbank.org/v2/country/{code}/indicator/" + ';'.join(INDICATORS)
    data = await read(client, url, source=2, format='json', mrnev=10, per_page=100)
    result = {}
    if isinstance(data, list) and len(data) == 2 and isinstance(data[1], list):
        for row in data[1]:
            if not isinstance(row, dict) or not isinstance(row.get('indicator'), dict):
                continue
            key = INDICATORS.get(row['indicator'].get('id'))
            year = str(row.get('date'))
            if len(year) != 4 or not year.isascii() or not year.isdigit() or not 1900 <= int(year) <= date.today().year:
                continue
            if not number(row.get('value')) or (key == 'population' and row['value'] <= 0):
                continue
            if key and row.get('countryiso3code') == REGISTRY[code]['iso3']:
                result.setdefault(key, []).append({'year': int(row['date']), 'value': row['value']})
    for series in result.values():
        series.sort(key=lambda item: -item['year'])
    return result


async def locate(client, code, name):
    data = await read(client, 'https://geocoding-api.open-meteo.com/v1/search',
                      name=name, countryCode=code, count=10, language='en')
    for row in data.get('results', []):
        if row.get('country_code') != code or row.get('name', '').casefold() != name.casefold():
            continue
        lat, lon = row.get('latitude'), row.get('longitude')
        if not (number(lat) and number(lon) and abs(lat) <= 90 and abs(lon) <= 180):
            continue
        point = dict(name=name, lat=lat, lon=lon, id=row['id'], type=row.get('feature_code', ''))
        if number(row.get('population')):
            point['population'] = row['population']
        if row.get('timezone'):
            try:
                ZoneInfo(row['timezone'])
                point['zone'] = row['timezone']
            except (ValueError, KeyError):
                pass
        return point


async def climate(client, point):
    data = await read(client, 'https://power.larc.nasa.gov/api/temporal/climatology/point',
                      parameters='T2M,PRECTOTCORR', community='AG', longitude=point['lon'],
                      latitude=point['lat'], format='JSON')
    if not data.get('header', {}).get('range'):
        return None
    values = data['properties']['parameter']
    series = [[values[key].get(month) for key in ('T2M', 'PRECTOTCORR')] for month in MONTHS]
    if all(number(t) and -100 <= t <= 70 and number(r) and r >= 0 for t, r in series):
        return {'period': data['header']['range'], 'months': series}


async def trade(client, code):
    reporters, partners, products = await asyncio.gather(*[
        read(client, f'{TRADE}/files/v1/app/reference/{name}.json')
        for name in ('Reporters', 'partnerAreas', 'HS')
    ])
    reporter = next((r['id'] for r in reporters.get('results', [])
                     if r.get('reporterCodeIsoAlpha2') == code and not r.get('isGroup')), None)
    if not reporter:
        return {}
    codes = {str(r['id']): r.get('PartnerCodeIsoAlpha2') for r in partners.get('results', [])
             if r.get('PartnerCodeIsoAlpha2') in REGISTRY and not r.get('isGroup')}
    labels = {str(r['id']): r['text'] for r in products.get('results', [])}
    url = TRADE + '/public/v1/preview/C/A/HS'
    year = date.today().year - 2
    args = dict(period=year, reporterCode=reporter, flowCode='X', partner2Code=0,
                customsCode='C00', motCode=0, maxRecords=500)
    markets, exports = await asyncio.gather(read(client, url, cmdCode='TOTAL', **args),
                                           read(client, url, cmdCode='AG2', partnerCode=0, **args))

    def top(data, key, lookup):
        rows = []
        for row in data.get('data') or []:
            value = row.get('primaryValue')
            identifier = str(row.get(key))
            label = lookup.get(identifier)
            if not label and key == 'cmdCode' and len(identifier) == 2 and identifier.isdigit():
                label = 'HS ' + identifier
            if (label and number(value) and value > 0 and row.get('refYear') == year
                    and row.get('reporterCode') == reporter and row.get('flowCode') == 'X'):
                rows.append({'label': label, 'value': value})
        return sorted(rows, key=lambda item: -item['value'])[:5]

    return {'year': year, 'partners': top(markets, 'partnerCode', codes),
            'exports': top(exports, 'cmdCode', labels)}


async def background(client, name):
    async def summary(title):
        page = quote(title.replace(' ', '_'), safe='')
        data = await read(client, 'https://en.wikipedia.org/api/rest_v1/page/summary/' + page)
        if data.get('type') == 'standard' and data.get('extract'):
            return {'url': 'https://en.wikipedia.org/wiki/' + page, 'text': data['extract'][:1300]}
    pages = await asyncio.gather(*(summary(title) for title in (name, 'History of ' + name, 'Culture of ' + name)))
    return [item for item in pages if item]


async def collect(tasks):
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    output = {}
    for name, result in zip(tasks, results):
        if isinstance(result, Exception):
            logger.info('Skipping unavailable country field %s: %s', name, type(result).__name__)
        elif result:
            output[name] = result
    return output


def client():
    return httpx.AsyncClient(timeout=5, headers={'User-Agent': 'CuriosityArchive/1.0 (country education)'})


@lru_cache(maxsize=512)
def _daily(code, day):
    return {}


async def country_data(code, research=False):
    entry = REGISTRY[code]
    day = date.today().isoformat()
    cache = _daily(code, day)
    async with client() as session:
        tasks = {}
        if 'indicators' not in cache:
            tasks['indicators'] = indicators(session, code)
        if 'capital' not in cache and entry['capitals']:
            tasks['capital'] = locate(session, code, entry['capitals'][0])
        if research:
            tasks['background'] = background(session, entry['name'])
            tasks['trade'] = trade(session, code)
        result = await collect(tasks)
    cache.update({k: result[k] for k in ('capital', 'indicators') if k in result})
    return {'retrieved': day, **cache, **result}


async def map_points(code, profile, guide, data):
    names = [city['name'] for city in profile['geography']['major_cities']]
    names += [place['name'] for place in profile['notable_places']]
    names += [point['name'] for point in guide['land']['locations']]
    capital = data.get('capital')
    async with client() as session:
        pending = {name: locate(session, code, name) for name in dict.fromkeys(names)
                   if name != (capital or {}).get('name')}
        points = await collect(pending)
        if capital:
            points = {capital['name']: dict(capital), **points}
        cities = [p for p in points.values() if p['type'].startswith('PPL')]
        normals = await collect({p['name']: climate(session, p) for p in cities[:3]})
        for name, record in normals.items():
            points[name]['climate'] = record
    return list(points.values())
