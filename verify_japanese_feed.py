#!/usr/bin/env python3
"""Check the live manifest and a small sample of the expansion files in the same release."""
import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from japanese_bundle import DIRECTORY, MAX_INDEX_BYTES, MAX_SHARD_BYTES, read_bundle
from market_feed import FeedError
from verify_public_feed import RETRY_DELAYS

BASE = 'https://pokeinvest-market-data.web.app/'


def verify_release(directory, *, now=None, opener=urlopen, sleep=time.sleep):
    now = now or datetime.now(timezone.utc)
    index, bundle = read_bundle(directory, now)
    sets = sorted(d['slug'] for d in index['sets'])
    samples = {sets[now.date().toordinal() % len(sets)]}
    if 'mega-dream-ex' in sets:
        samples.add('mega-dream-ex')
    paths = [f'/{DIRECTORY}/index.json', *(f'/{DIRECTORY}/{s}.json' for s in sorted(samples))]
    for path in paths:
        expected = bundle[path]
        # A version-specific query avoids spending daily requests on the CDN's previous cache entry.
        url = BASE.rstrip('/') + path + '?v=' + hashlib.sha256(expected).hexdigest()[:16]
        req = Request(url, headers={'Accept': 'application/json', 'Accept-Encoding': 'identity',
                                    'Cache-Control': 'no-cache', 'User-Agent': 'PokeInvestJapaneseFeedVerifier/1.0'})
        limit = MAX_INDEX_BYTES if path.endswith('/index.json') else MAX_SHARD_BYTES
        for delay in (*RETRY_DELAYS, None):
            try:
                with opener(req, timeout=20) as response:
                    if response.status != 200 or response.geturl() != url:
                        raise FeedError('Unexpected Japanese price verification response')
                    if response.headers.get_content_type() != 'application/json':
                        raise FeedError('Unexpected Japanese price response type')
                    if response.read(limit + 1) == expected:
                        break
            except HTTPError as error:
                if error.code != 404:
                    raise
            if delay is None:
                raise FeedError(f'Public Japanese price bytes do not match the release at {path}')
            sleep(delay)
    return {'sourceBuildAt': index['sourceBuildAt'], 'sets': len(sets), 'prices': index['priceCount'], 'verifiedPaths': paths}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-dir', type=Path, required=True)
    print(verify_release(parser.parse_args().expected_dir))
