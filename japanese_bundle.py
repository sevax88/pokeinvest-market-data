"""Validate and read the indexed Japanese standard-printing USD price files."""
import hashlib
from pathlib import Path
import re

from market_feed import FeedError, SUBTYPES, instant, integer, json_loads, positive

# TCGplayer distinguishes print run as part of the exact Japanese product subtype.
JAPANESE_SUBTYPES = SUBTYPES | {'1st Edition', '1st Edition Holofoil', 'Unlimited', 'Unlimited Holofoil'}
DIRECTORY = 'japanese-prices'
MAX_INDEX_BYTES = 1024 * 1024
MAX_SHARD_BYTES = 1024 * 1024
MAX_BUNDLE_BYTES = 32 * 1024 * 1024
MAX_SETS = 1024
SLUG = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


def _read(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise FeedError('Expected a regular Japanese price file')
    with path.open('rb') as f:
        body = f.read(limit + 1)
    if not body or len(body) > limit:
        raise FeedError('Invalid Japanese price file size')
    return body


def _json(body, limit):
    if not body or len(body) > limit:
        raise FeedError('Invalid Japanese price file size')
    obj = json_loads(body)
    if (not isinstance(obj, dict) or type(obj.get('schemaVersion')) is not int or obj['schemaVersion'] != 1
            or obj.get('source') != 'TCGCSV' or obj.get('currency') != 'USD' or obj.get('categoryId') != 85):
        raise FeedError('Invalid Japanese price file header')
    return obj


def validate_index(body, now):
    index = _json(body, MAX_INDEX_BYTES)
    fields = {'schemaVersion', 'source', 'currency', 'categoryId', 'sourceBuildAt', 'sets',
              'catalogSets', 'matchedSets', 'priceCount'}
    if (set(index) != fields or any(not integer(index[k]) for k in ('catalogSets', 'matchedSets', 'priceCount'))
            or not isinstance(index['sets'], list) or not 0 < len(index['sets']) <= index['matchedSets']
            or not index['matchedSets'] <= min(MAX_SETS, index['catalogSets'])):
        raise FeedError('Invalid Japanese index or totals')
    build = instant(index['sourceBuildAt'])
    if build > now:
        raise FeedError('Future Japanese price index')
    slugs, groups = set(), set()
    for d in index['sets']:
        if (not isinstance(d, dict) or set(d) != {'slug', 'groupId', 'sourcePublishedAt', 'priceCount', 'sha256'}
                or not isinstance(d['slug'], str) or not 0 < len(d['slug']) <= 100
                or not SLUG.fullmatch(d['slug']) or d['slug'] == 'index' or not integer(d['groupId'])
                or not integer(d['priceCount']) or d['priceCount'] > 10_000 or not isinstance(d['sha256'], str)
                or not re.fullmatch('[0-9a-f]{64}', d['sha256']) or instant(d['sourcePublishedAt']) > build
                or d['slug'] in slugs or d['groupId'] in groups):
            raise FeedError('Invalid or duplicate Japanese set descriptor')
        slugs.add(d['slug'])
        groups.add(d['groupId'])
    if sum(d['priceCount'] for d in index['sets']) != index['priceCount']:
        raise FeedError('Japanese price index count mismatch')
    return index


def validate_shard(body, descriptor, build, now):
    if hashlib.sha256(body).hexdigest() != descriptor['sha256']:
        raise FeedError('Japanese price file digest mismatch')
    shard = _json(body, MAX_SHARD_BYTES)
    fields = {'schemaVersion', 'source', 'currency', 'categoryId', 'groupId', 'set', 'setCode',
              'sourceBuildAt', 'sourcePublishedAt', 'prices'}
    if (set(shard) != fields or shard['groupId'] != descriptor['groupId']
            or shard['set'] != 'japanese/' + descriptor['slug'] or not isinstance(shard['setCode'], str)
            or shard['sourcePublishedAt'] != descriptor['sourcePublishedAt']
            or not instant(shard['sourcePublishedAt']) <= instant(shard['sourceBuildAt']) <= build <= now
            or not isinstance(shard['prices'], list) or len(shard['prices']) != descriptor['priceCount']):
        raise FeedError('Inconsistent Japanese pricing shard')
    rows, products = set(), set()
    for row in shard['prices']:
        if (not isinstance(row, dict) or set(row) != {'id', 'name', 'number', 'productId', 'finish', 'usd'}
                or any(not isinstance(row[k], str) or not row[k].strip() for k in ('id', 'name', 'number'))
                or not integer(row['productId']) or not positive(row['usd']) or row['finish'] not in JAPANESE_SUBTYPES
                or row['productId'] in products or row['id'] in rows):
            raise FeedError('Invalid or duplicate Japanese price')
        products.add(row['productId'])
        rows.add(row['id'])
    return shard


def read_bundle(directory, now):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise FeedError('Missing Japanese price directory')
    body = _read(directory / 'index.json', MAX_INDEX_BYTES)
    index = validate_index(body, now)
    entries = {d['slug'] + '.json': d for d in index['sets']}
    if {entry.name for entry in directory.iterdir()} != set(entries) | {'index.json'}:
        raise FeedError('Japanese prices must contain exactly the indexed set files')
    bodies = {'/' + DIRECTORY + '/index.json': body}
    size = len(body)
    for filename, descriptor in entries.items():
        raw = _read(directory / filename, MAX_SHARD_BYTES)
        size += len(raw)
        if size > MAX_BUNDLE_BYTES:
            raise FeedError('Japanese price bundle is too large')
        validate_shard(raw, descriptor, instant(index['sourceBuildAt']), now)
        bodies[f'/{DIRECTORY}/{filename}'] = raw
    return index, bodies
