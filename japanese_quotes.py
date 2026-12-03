"""Publish dated, exactly matched standard-printing prices from the Japanese market."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import tempfile
from collections import Counter, defaultdict
from datetime import datetime
import re
from pathlib import Path
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from japanese_set_aliases import has_title_alias
from japanese_bundle import MAX_BUNDLE_BYTES, MAX_INDEX_BYTES, MAX_SHARD_BYTES, MAX_SETS, validate_index, validate_shard
from market_feed import (FeedError, HttpClient, UTC, USER_AGENT, atomic_json, fresh, instant, integer,
                         iso, json_loads, positive, publication_date, results)

JAPANESE_CATEGORY = 85
FINISHES = {'holo': 'Holofoil', 'non_holo': 'Normal', 'reverse_holo': 'Reverse Holofoil'}


def key(label: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', label).replace('’', "'").casefold().split())


def title_key(label: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', key(label)) if not unicodedata.combining(c))


def slug_for(identity):
    if not isinstance(identity, str) or not re.fullmatch(r'japanese/[a-z0-9]+(?:-[a-z0-9]+)*', identity) or len(identity) > len('japanese/') + 100:
        raise FeedError('Invalid Japanese expansion slug')
    return identity.split('/', 1)[1]


def group_candidates(archive, groups):
    name = title_key(archive.get('englishName') or '')
    if archive.get('catalog') != 'japanese' or archive.get('language') != 'ja' or not name:
        return []
    code = key(archive.get('printedCode') or '')
    matches = []
    for group in groups:
        if group.get('categoryId') != JAPANESE_CATEGORY or not integer(group.get('groupId')):
            continue
        abbrev = key(group.get('abbreviation') or '')
        if code and abbrev and code != abbrev:
            continue
        title = title_key(group.get('name') or '')
        titles = {title}
        if abbrev and title.startswith(abbrev + ': '):
            title = title[len(abbrev) + 2:]
            titles.add(title)
        if code and abbrev == code and title.startswith('high class pack: '):
            titles.add(title.removeprefix('high class pack: '))
        if name in titles or (code and abbrev == code and has_title_alias(
                archive['printedCode'], group['abbreviation'], archive['englishName'], group['name'])):
            matches.append(group)
    return matches


def find_group(archive: dict, groups: list[dict]) -> dict:
    matches = group_candidates(archive, groups)
    if len(matches) != 1:
        raise FeedError('Expected exactly one matching Pokemon Japan group')
    return matches[0]


class NoQuotes(FeedError):
    """No one-to-one print/market-price matches in an otherwise complete source."""


def number_key(number):
    # Only normalize zero padding in fully numeric collector fractions; never drop the denominator.
    match = re.fullmatch(r'([0-9]{1,5})\s*/\s*([0-9]{1,5})', number)
    return f'{int(match[1])}/{int(match[2])}' if match else number


def market_finish(variant):
    if any(variant.get(field) is not None for field in ('stamp', 'material', 'eReaderStrip')):
        return None
    finish, name = variant.get('finish'), variant.get('name')
    labels = {'1st Edition': 'first_edition', 'Unlimited': 'unlimited'}
    if name not in (None, 'Standard', *labels):
        return None
    edition = labels.get(name)
    for field in ('edition', 'printRun', 'editionMark'):
        value = variant.get(field)
        if value is None:
            continue
        if value not in ('first_edition', 'unlimited') or edition is not None and value != edition:
            return None
        edition = value
    if edition:
        label = '1st Edition' if edition == 'first_edition' else 'Unlimited'
        return {'non_holo': label, 'holo': label + ' Holofoil'}.get(finish)
    return FINISHES.get(finish)


def print_name_key(name):
    # CardCorpus writes the printed Delta Species symbol while TCGplayer spells the same suffix out.
    value = key(name)
    if value.endswith(' (delta species)'):
        return value.removesuffix(' (delta species)') + ' δ'
    return value


def make_snapshot(archive, group, products, prices, published, build):
    find_group(archive, [group])
    if published > build:
        raise FeedError('Price file is newer than source build')
    names = defaultdict(list)
    for product in products:
        if (product.get('categoryId') != JAPANESE_CATEGORY or product.get('groupId') != group['groupId']
                or not integer(product.get('productId'))):
            raise FeedError('Unexpected product identity')
        numbers = [e.get('value') for e in (product.get('extendedData') or []) if e.get('name') == 'Number']
        if len(numbers) != 1 or not isinstance(numbers[0], str):
            continue
        number = numbers[0].strip()
        if not any(c.isdigit() for c in number):
            continue
        # TCGplayer appends the collector number to distinguish different arts of one card.
        # Keep variant descriptions (stamps, misprints, etc.) in the identity.
        name = product.get('name') or ''
        title, sep, suffix = name.rpartition(' - ')
        if sep and number_key(suffix) == number_key(number):
            name = title
        names[(number_key(number), print_name_key(name))].append(product['productId'])
    quotes = defaultdict(list)
    for price in prices:
        quotes[(price.get('productId'), price.get('subTypeName'))].append(price.get('marketPrice'))
    found = []
    for card in archive['cards']:
        if card.get('language') != 'ja' or card.get('set') != archive['id'] or not card.get('englishName'):
            continue
        defaults = [v for v in card.get('variants', []) if v.get('id') == card.get('defaultVariant') and v.get('role') == 'standard']
        finish = market_finish(defaults[0]) if len(defaults) == 1 else None
        number = (card.get('number') or {}).get('printed') or ''
        ids = names[(number_key(number), print_name_key(card['englishName']))]
        if not finish or len(ids) != 1:
            continue
        values = quotes[(ids[0], finish)]
        if len(values) == 1 and positive(values[0]):
            found.append({'id': card['id'], 'name': card['englishName'], 'number': number, 'productId': ids[0],
                          'finish': finish, 'usd': values[0]})
    if len({c['id'] for c in found}) != len(found):
        raise FeedError('Duplicate archive identities')
    # Reprints can use the same name and collector number. One product must identify one archive card.
    product_counts = Counter(row['productId'] for row in found)
    found = [row for row in found if product_counts[row['productId']] == 1]
    if not found:
        raise NoQuotes('No unambiguous standard prices in this group')
    return {'schemaVersion': 1, 'source': 'TCGCSV', 'currency': 'USD', 'categoryId': JAPANESE_CATEGORY,
            'groupId': group['groupId'], 'set': archive['id'], 'setCode': archive.get('printedCode') or archive.get('code') or '',
            'sourcePublishedAt': iso(published), 'sourceBuildAt': iso(build), 'prices': found}


def sync(slug: str, output_dir: Path):
    if not re.fullmatch('[a-zA-Z0-9_-]{1,100}', slug):
        raise FeedError('Invalid expansion slug')
    client = HttpClient()
    build = instant(client.get('/last-updated.txt').body.decode().strip())
    if not fresh(build, datetime.now(UTC)):
        raise FeedError('The source build is old or future-dated')
    output = output_dir / (slug + '.json')
    if output.exists():
        old = json_loads(output.read_bytes())
        previous = instant(old['sourceBuildAt'])
        if previous > build:
            raise FeedError('Source build regressed')
        if previous == build and old.get('set') == 'japanese/' + slug:
            return
    url = 'https://raw.githubusercontent.com/cardcorpus/pokemon-card-dataset/main/v1/sets/japanese/' + slug + '.json'
    with urlopen(Request(url, headers={'User-Agent': USER_AGENT}), timeout=20) as source:
        payload = source.read(8 * 1024 * 1024 + 1)
    if len(payload) > 8 * 1024 * 1024:
        raise FeedError('Archive expansion too large')
    archive = json_loads(payload)
    if archive.get('id') != 'japanese/' + slug:
        raise FeedError('Archive expansion mismatch')
    group = find_group(archive, results(client.get('/tcgplayer/85/groups').body))
    prefix = '/tcgplayer/85/' + str(group['groupId'])
    products = results(client.get(prefix + '/products').body)
    response = client.get(prefix + '/prices')
    published = publication_date(response.last_modified)
    if not published or not fresh(published, datetime.now(UTC)):
        raise FeedError('Missing or stale price file')
    atomic_json(output, make_snapshot(archive, group, products, results(response.body), published, build))


ARCHIVE = 'https://raw.githubusercontent.com/cardcorpus/pokemon-card-dataset/main/v1/sets/japanese'
PREVIOUS = 'https://pokeinvest-market-data.web.app/japanese-prices/index.json'


def encode(value):
    return (json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode()


def fetch(url, limit, missing_ok=False):
    request = Request(url, headers={'User-Agent': USER_AGENT, 'Accept-Encoding': 'gzip'})
    try:
        with urlopen(request, timeout=20) as response:
            if response.status != 200 or response.geturl() != url:
                raise FeedError('Unexpected response while loading Japanese market data')
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise FeedError('Response too large')
            encoding = response.headers.get('Content-Encoding', '').lower()
            if encoding == 'gzip':
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                    raw = stream.read(limit + 1)
            elif encoding not in ('', 'identity'):
                raise FeedError('Unsupported content encoding')
            if len(raw) > limit:
                raise FeedError('Decompressed response too large')
            return raw
    except HTTPError as error:
        if missing_ok and error.code == 404:
            return None
        raise FeedError(f'HTTP {error.code} for {url}') from error
    except (OSError, EOFError, URLError) as error:
        raise FeedError(f'Failed to read {url}') from error


def previous_bundle(url, cache, now, restore=False, get=fetch):
    local = cache / 'index.json'
    if url:
        if url != PREVIOUS:
            raise FeedError('Expected the dedicated Firebase Japanese index URL')
        raw = get(url, MAX_INDEX_BYTES, missing_ok=not restore)
    else:
        if local.is_symlink() or local.is_file() and local.stat().st_size > MAX_INDEX_BYTES:
            raise FeedError('Invalid previous Japanese cache index')
        raw = local.read_bytes() if local.is_file() else None
    if raw is None:
        if restore:
            raise FeedError('Missing previous Japanese publication')
        return None
    index = validate_index(raw, now)
    files = {'index.json': raw}
    size = len(raw)
    for d in index['sets']:
        name = d['slug'] + '.json'
        path = cache / name
        body = path.read_bytes() if path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_SHARD_BYTES else None
        if body is None or hashlib.sha256(body).hexdigest() != d['sha256']:
            if not url:
                raise FeedError('Incomplete previous Japanese cache')
            body = get(url.rsplit('/', 1)[0] + '/' + name, MAX_SHARD_BYTES)
        validate_shard(body, d, instant(index['sourceBuildAt']), now)
        size += len(body)
        if size > MAX_BUNDLE_BYTES:
            raise FeedError('Excessive Japanese bundle size')
        files[name] = body
    return files


def write_bundle(directory, files):
    directory.parent.mkdir(parents=True, exist_ok=True)
    # Construct the complete bundle next to the destination; Hosting publishes the whole validated release atomically.
    with tempfile.TemporaryDirectory(prefix='.jp-', dir=directory.parent) as tempdir:
        staging, original = Path(tempdir) / 'new', Path(tempdir) / 'previous'
        staging.mkdir()
        for name, body in files.items():
            (staging / name).write_bytes(body)
        if directory.exists():
            if directory.is_symlink() or not directory.is_dir() or any(
                p.is_symlink() or not p.is_file() or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*\.json', p.name)
                for p in directory.iterdir()):
                raise FeedError('Unexpected Japanese output directory contents')
            os.rename(directory, original)
        try:
            os.rename(staging, directory)
        except OSError:
            if original.exists():
                os.rename(original, directory)
            raise


def collection(body):
    rows = results(body)
    declared = json_loads(body).get('totalItems')
    if declared is not None and (type(declared) is not int or declared != len(rows)):
        raise FeedError('Incomplete Japanese source collection')
    return rows


def match_sets(index, groups, now):
    sets = index.get('sets')
    if (index.get('catalog') != 'japanese' or not isinstance(sets, list) or not 0 < len(sets) <= MAX_SETS
            or index.get('setCount') != len(sets) or not 0 < len(groups) <= MAX_SETS):
        raise FeedError('Invalid Japanese expansion index')
    if any(g.get('categoryId') != JAPANESE_CATEGORY or not integer(g.get('groupId')) or not g.get('name') for g in groups):
        raise FeedError('Invalid Japanese market group')
    if len({g['groupId'] for g in groups}) != len(groups):
        raise FeedError('Duplicate Japanese market groups')
    slugs = [slug_for(s['id']) for s in sets]
    if len(set(slugs)) != len(slugs) or 'index' in slugs:
        raise FeedError('Duplicate/reserved archive identity')
    released = [s for s in sets if (s.get('released') or {}).get('date', '') <= now.date().isoformat()]
    candidates = [(s, group_candidates(s, groups)) for s in released]
    # A provider group must be compatible with only one archive set, including other ambiguous archive candidates.
    used = Counter(g['groupId'] for _, gs in candidates for g in gs)
    matches = [(s, gs[0]) for s, gs in candidates if len(gs) == 1 and used[gs[0]['groupId']] == 1]
    if not matches:
        raise FeedError('No unambiguous Japanese expansion identities')
    return len(released), matches


def generate(client, load_archive, now, previous=None, rebuild_same_build=False):
    def build_date():
        return instant(client.get('/last-updated.txt').body.decode().strip())
    build = build_date()
    if not fresh(build, now):
        raise FeedError('Japanese source build is stale or future-dated')
    prior = validate_index(previous['index.json'], now) if previous else None
    if prior:
        prior_build = instant(prior['sourceBuildAt'])
        if build < prior_build:
            raise FeedError('Japanese source build regressed')
        if build == prior_build and not rebuild_same_build:
            return previous
    index = load_archive(None)
    catalog_count, matched = match_sets(index, collection(client.get('/tcgplayer/85/groups').body), now)
    old = {x['slug']: x for x in prior['sets']} if prior else {}
    files, descriptors = {}, []
    for summary, group in sorted(matched, key=lambda pair: pair[0]['id']):
        slug, gid = slug_for(summary['id']), group['groupId']
        prefix = f'/tcgplayer/85/{gid}'
        response = client.get(prefix + '/prices')
        published = publication_date(response.last_modified)
        if published and published > build:
            raise FeedError(f'Japanese group {gid} is ahead of the source build')
        descriptor = old.get(slug)
        if descriptor and descriptor['groupId'] != gid:
            raise FeedError(f'Japanese group identity changed for {slug}')
        if descriptor and published and published < instant(descriptor['sourcePublishedAt']):
            raise FeedError(f'Japanese publication date regressed for {slug}')
        if not published:
            # Retain the actual previous source date; never date old prices with the current day.
            if descriptor and not rebuild_same_build:
                files[slug + '.json'] = previous[slug + '.json']
                descriptors.append(descriptor)
            continue
        archive = load_archive(slug)
        if any(archive.get(k) != summary.get(k) for k in ('id','printedCode','code','catalog','language','englishName','cardCount')) or (
                not isinstance(archive.get('cards'), list) or len(archive['cards']) != summary['cardCount']):
            raise FeedError(f'Archive index and set disagree for {slug}')
        products = collection(client.get(prefix + '/products').body)
        prices = collection(response.body)
        if descriptor and (not products or not prices):
            raise FeedError(f'Previously priced Japanese set has an empty source collection: {slug}')
        try:
            snapshot = make_snapshot(archive, group, products, prices, published, build)
        except NoQuotes:
            continue
        body = encode(snapshot)
        d = {'slug': slug, 'groupId': gid, 'sourcePublishedAt': iso(published),
             'priceCount': len(snapshot['prices']), 'sha256': hashlib.sha256(body).hexdigest()}
        validate_shard(body, d, build, now)
        files[slug + '.json'] = body
        descriptors.append(d)
    if build_date() != build:
        raise FeedError('Japanese source build changed during ingestion; previous publication retained')
    manifest = {'schemaVersion': 1, 'source': 'TCGCSV', 'currency': 'USD', 'categoryId': JAPANESE_CATEGORY,
                'sourceBuildAt': iso(build), 'sets': descriptors, 'catalogSets': catalog_count,
                'matchedSets': len(matched), 'priceCount': sum(d['priceCount'] for d in descriptors)}
    files['index.json'] = encode(manifest)
    validate_index(files['index.json'], now)
    if sum(map(len, files.values())) > MAX_BUNDLE_BYTES:
        raise FeedError('Generated Japanese data exceeds publication limits')
    return files


def sync_all(output, cache, previous_url=None, restore=False, rebuild_same_build=False):
    now = datetime.now(UTC)
    previous = previous_bundle(previous_url, cache, now, restore)
    if restore:
        files = previous
    else:
        def load(slug):
            path = ARCHIVE + (('/' + slug) if slug else '') + '.json'
            return json_loads(fetch(path, 8 * 1024 * 1024))
        files = generate(HttpClient(), load, now, previous, rebuild_same_build)
    write_bundle(output, files)
    write_bundle(cache, files)
    index = json_loads(files['index.json'])
    print(f"Japanese market: {index['priceCount']} standard prints in {len(index['sets'])} published sets, "
          f"{index['matchedSets']} matched / {index['catalogSets']} catalog sets, source build {index['sourceBuildAt']}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--all', action='store_true')
    mode.add_argument('--restore-previous', action='store_true')
    parser.add_argument('--output-dir', type=Path, default=Path('public/japanese-prices'))
    parser.add_argument('--state-dir', type=Path, default=Path('.state/japanese'))
    parser.add_argument('--previous-index-url')
    parser.add_argument('--rebuild-same-build', action='store_true', help='Recompute a published snapshot after a change in printing identification rules')
    parser.add_argument('slug', nargs='?', help='Single expansion for an offline app asset')
    parser.add_argument('asset_dir', type=Path, nargs='?')
    args = parser.parse_args()
    if args.rebuild_same_build and not args.all:
        parser.error('--rebuild-same-build requires --all')
    if args.all or args.restore_previous:
        if args.slug or args.asset_dir:
            parser.error('Do not combine bulk and single-expansion modes')
        sync_all(args.output_dir, args.state_dir, args.previous_index_url, args.restore_previous, args.rebuild_same_build)
    elif args.slug and args.asset_dir:
        sync(args.slug, args.asset_dir)
    else:
        parser.error('Use --all, --restore-previous, or specify a slug and asset directory')
