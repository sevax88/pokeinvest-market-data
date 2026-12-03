from copy import deepcopy
from datetime import datetime, timezone
from email.message import Message
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit

from japanese_bundle import read_bundle, validate_index, validate_shard
from market_feed import FeedError, instant
from verify_japanese_feed import verify_release

NOW = instant('2026-12-03T15:00:00Z')
BUILD = '2026-12-02T20:05:44Z'
PUBLISHED = '2026-12-02T20:03:00Z'


def encoded(data):
    return json.dumps(data).encode()


def sample_bundle(directory):
    directory.mkdir(exist_ok=True)
    slug = 'mega-dream-ex'
    row = {'id': '227', 'name': 'Mega Diancie ex', 'number': '227/193', 'productId': 665899,
           'finish': 'Holofoil', 'usd': 3}
    header = {'schemaVersion': 1, 'categoryId': 85, 'currency': 'USD', 'source': 'TCGCSV'}
    data = {**header, 'groupId': 24499, 'set': 'japanese/' + slug, 'setCode': 'M2a',
            'sourcePublishedAt': PUBLISHED, 'sourceBuildAt': BUILD, 'prices': [row]}
    raw = encoded(data)
    descriptor = {'slug': slug, 'groupId': 24499, 'sourcePublishedAt': PUBLISHED, 'priceCount': 1,
                  'sha256': hashlib.sha256(raw).hexdigest()}
    manifest = {**header, 'sourceBuildAt': BUILD, 'priceCount': 1, 'catalogSets': 4,
                'matchedSets': 1, 'sets': [descriptor]}
    (directory / 'index.json').write_bytes(encoded(manifest))
    (directory / f'{slug}.json').write_bytes(raw)
    return manifest, data


class JapaneseBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.index, self.shard = sample_bundle(self.root)

    def test_only_indexed_files_are_published(self):
        manifest, files = read_bundle(self.root, NOW)
        self.assertEqual(manifest, self.index)
        self.assertEqual(set(files), {'/japanese-prices/index.json', '/japanese-prices/mega-dream-ex.json'})
        (self.root / 'extra.json').write_text('private', encoding='utf-8')
        with self.assertRaises(FeedError):
            read_bundle(self.root, NOW)

    def test_hashes_paths_duplicates_and_future_dates(self):
        for fault in ({'slug': '../file'}, {'slug': 'index'}, {'sha256': 'secret'}, {'sourcePublishedAt': '2030-01-01T00:00:00Z'}):
            manifest = deepcopy(self.index)
            manifest['sets'][0].update(fault)
            with self.subTest(fault=fault), self.assertRaises(FeedError):
                validate_index(encoded(manifest), NOW)
        manifest = deepcopy(self.index)
        manifest['sets'] *= 2
        manifest.update(matchedSets=2, priceCount=2)
        with self.assertRaises(FeedError):
            validate_index(encoded(manifest), NOW)
        (self.root / 'mega-dream-ex.json').write_bytes(encoded({}))
        with self.assertRaises(FeedError):
            read_bundle(self.root, NOW)

    def test_substituting_identity_currency_or_types_is_rejected(self):
        for fault in ({'currency': 'JPY'}, {'groupId': 3}, {'set': 'japanese/another-set'}, {'prices': []}):
            shard = {**self.shard, **fault}
            body = encoded(shard)
            descriptor = {**self.index['sets'][0], 'sha256': hashlib.sha256(body).hexdigest()}
            with self.subTest(fault=fault), self.assertRaises(FeedError):
                validate_shard(body, descriptor, instant(BUILD), NOW)

    def test_japanese_print_runs_remain_distinct_and_unrecognized_labels_are_rejected(self):
        for finish in ('1st Edition', '1st Edition Holofoil', 'Unlimited', 'Unlimited Holofoil', '1st Edition Reverse'):
            shard = deepcopy(self.shard)
            shard['prices'][0]['finish'] = finish
            shard['sourcePublishedAt'] = '2026-11-15T19:56:00Z'
            raw = encoded(shard)
            descriptor = {**self.index['sets'][0], 'sha256': hashlib.sha256(raw).hexdigest(),
                          'sourcePublishedAt': shard['sourcePublishedAt']}
            with self.subTest(finish=finish):
                if finish == '1st Edition Reverse':
                    with self.assertRaises(FeedError):
                        validate_shard(raw, descriptor, instant(BUILD), NOW)
                else:
                    checked = validate_shard(raw, descriptor, instant(BUILD), NOW)
                    self.assertEqual(checked['prices'][0]['finish'], finish)
                    self.assertEqual(checked['sourcePublishedAt'], '2026-11-15T19:56:00Z')

    def test_earlier_verified_build_can_be_retained_with_true_dates(self):
        descriptor = self.index['sets'][0]
        self.assertEqual(validate_shard(encoded(self.shard), descriptor, NOW, NOW), self.shard)

    def test_symlink_rejected(self):
        (self.root / 'mega-dream-ex.json').unlink()
        (self.root / 'mega-dream-ex.json').symlink_to(self.root / 'index.json')
        with self.assertRaises(FeedError):
            read_bundle(self.root, NOW)

    def test_public_verification_checks_expected_bytes_and_retries_cached_content(self):
        class Reply:
            status = 200
            headers = Message()
            headers['Content-Type'] = 'application/json'
            def __init__(self, req, body):
                self.url, self.body = req.full_url, body
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def geturl(self): return self.url
            def read(self, limit): return self.body[:limit]
        urls, waits = [], []
        def opener(req, timeout):
            urls.append(req.full_url)
            filename = urlsplit(req.full_url).path.rsplit('/', 1)[-1]
            return Reply(req, b'cached' if len(urls) == 1 else (self.root / filename).read_bytes())
        report = verify_release(self.root, now=NOW, opener=opener, sleep=waits.append)
        self.assertEqual(waits, [5])
        self.assertEqual(report['sets'], 1)
        self.assertTrue(all(url.startswith('https://pokeinvest-market-data.web.app/japanese-prices/') for url in urls))
        self.assertEqual(len(urls), 3)
