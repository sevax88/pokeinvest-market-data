from datetime import datetime, timezone
import unittest

from japanese_quotes import FeedError, find_group, make_snapshot

JP = 'japanese/mega-dream-ex'
CARD = {'id':'227', 'set':JP, 'language':'ja', 'englishName':'Mega Diancie ex',
        'number':{'short':'227','printed':'227/193'}, 'defaultVariant':'holo',
        'variants':[{'id':'holo','role':'standard','finish':'holo'},
                    {'id':'texture-error','role':'error','finish':'holo'}]}
ARCHIVE = {'id':JP, 'catalog':'japanese', 'language':'ja', 'englishName':'MEGA Dream ex',
           'printedCode':'M2a', 'cards':[CARD]}
GROUP = {'categoryId':85,'groupId':24499,'name':'M2a: High Class Pack: MEGA Dream ex','abbreviation':'M2a'}
PRODUCT = {'productId':665899,'categoryId':85,'groupId':24499,'name':'Mega Diancie ex - 227/193',
           'extendedData':[{'name':'Number','value':'227/193'}]}
PRICE = {'productId':665899,'subTypeName':'Holofoil','marketPrice':3.0}
DATE = datetime(2026,12,2,20,3,tzinfo=timezone.utc)


class JapaneseQuotesTest(unittest.TestCase):
    def test_excludes_error_wrong_number_language_and_another_finish(self):
        error = dict(PRODUCT, productId=111, name='Mega Diancie ex (Texture Error) - 227/193')
        other = dict(PRODUCT, productId=222, name='Mega Diancie ex - 238/193',
                     extendedData=[{'name':'Number','value':'238/193'}])
        cards = [CARD, dict(CARD, language='ko', id='227-ko'), dict(CARD, id='227-error', defaultVariant='texture-error')]
        file = make_snapshot(dict(ARCHIVE,cards=cards), GROUP, [PRODUCT, error, other],
                             [PRICE, dict(PRICE, productId=111), dict(PRICE, productId=222),
                              dict(PRICE, marketPrice=1, subTypeName='Normal')], DATE, DATE)
        self.assertEqual(1,len(file['prices']))
        self.assertEqual(665899,file['prices'][0]['productId'])
        self.assertEqual('Holofoil',file['prices'][0]['finish'])
        self.assertEqual('2026-12-02T20:03:00Z',file['sourcePublishedAt'])

    def test_conflicting_products_and_groups_fail_closed(self):
        with self.assertRaises(FeedError):
            make_snapshot(ARCHIVE, GROUP, [PRODUCT,dict(PRODUCT,productId=333)], [PRICE], DATE, DATE)
        with self.assertRaises(FeedError):
            make_snapshot(dict(ARCHIVE, cards=[CARD, dict(CARD, id='227-alt')]), GROUP, [PRODUCT], [PRICE], DATE, DATE)
        for groups in [[dict(GROUP, categoryId=3)], [GROUP,GROUP], [dict(GROUP,name='M2a: Wrong expansion')]]:
            with self.assertRaises(FeedError):
                find_group(ARCHIVE, groups)
        with self.assertRaises(FeedError):
            make_snapshot(ARCHIVE, GROUP, [dict(PRODUCT, groupId=99)], [PRICE], DATE, DATE)


class JapaneseDailyTest(unittest.TestCase):
    def setUp(self):
        from copy import deepcopy
        from datetime import timedelta
        from japanese_quotes import encode
        self.now = DATE + timedelta(hours=5)
        self.a = dict(deepcopy(ARCHIVE), cardCount=1)
        self.summary = {k:v for k,v in self.a.items() if k != 'cards'}
        self.index = {'catalog':'japanese', 'setCount':1, 'sets':[self.summary]}
        from market_feed import Response
        self.sources = {'/last-updated.txt': Response(200, {}, b'2026-12-02T20:05:00Z')}
        for path, data in [('groups',[GROUP]), ('24499/products',[PRODUCT]), ('24499/prices',[PRICE])]:
            self.sources['/tcgplayer/85/' + path] = Response(200, {'last-modified':'Wed, 02 Dec 2026 20:03:00 GMT'},
                encode({'success':True,'errors':[],'results':data,'totalItems':len(data)}))
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        return self.sources[path]

    def generate(self, previous=None):
        from japanese_quotes import generate, slug_for
        return generate(self, {None:self.index, slug_for(JP):self.a}.__getitem__, self.now, previous)

    def test_bulk_produces_verified_bundle_and_replays_same_build_without_redownloading(self):
        from japanese_quotes import json_loads
        from japanese_bundle import validate_index
        files = self.generate()
        index = validate_index(files['index.json'], self.now)
        self.assertEqual((1,1,1), (index['catalogSets'],index['matchedSets'],index['priceCount']))
        self.assertEqual('mega-dream-ex', index['sets'][0]['slug'])
        self.assertEqual(665899,json_loads(files['mega-dream-ex.json'])['prices'][0]['productId'])
        self.calls.clear()
        self.assertEqual(files,self.generate(files))
        self.assertEqual(['/last-updated.txt'], self.calls)

    def test_true_old_publication_date_is_preserved_and_missing_date_cannot_refresh_it(self):
        from japanese_quotes import json_loads
        self.sources['/tcgplayer/85/24499/prices'].headers['last-modified'] = 'Sun, 01 Nov 2026 12:30:00 GMT'
        files = self.generate()
        self.assertEqual('2026-11-01T12:30:00Z',json_loads(files['mega-dream-ex.json'])['sourcePublishedAt'])
        self.sources['/last-updated.txt'].body = b'2026-12-02T20:08:00Z'
        self.sources['/tcgplayer/85/24499/prices'].headers.clear()
        self.assertEqual(files['mega-dream-ex.json'], self.generate(files)['mega-dream-ex.json'])

    def test_regression_empty_prior_group_and_source_race_reject_incomplete_publication(self):
        from japanese_quotes import encode
        files = self.generate()
        self.sources['/last-updated.txt'].body = b'2026-12-02T20:02:00Z'
        with self.assertRaises(FeedError):
            self.generate(files)
        self.sources['/last-updated.txt'].body = b'2026-12-02T20:08:00Z'
        self.sources['/tcgplayer/85/24499/prices'].body = encode({'success':True,'errors':[],'results':[]})
        with self.assertRaises(FeedError):
            self.generate(files)
        self.sources['/tcgplayer/85/24499/products'].body = encode({'success':True,'errors':[],'results':[PRODUCT],'totalItems':123})
        with self.assertRaises(FeedError):
            self.generate()

    def test_exact_first_and_unlimited_editions_require_their_own_price_and_ignore_stamps(self):
        from japanese_quotes import NoQuotes
        for label, finish, expected in [('1st Edition','non_holo','1st Edition'),('1st Edition','holo','1st Edition Holofoil'),
                                        ('Unlimited','non_holo','Unlimited'),('Unlimited','holo','Unlimited Holofoil')]:
            self.a['cards'][0]['variants'][0].update(name=label,finish=finish)
            regular = dict(PRICE, subTypeName='Normal',marketPrice=10)
            price = dict(PRICE, subTypeName=expected,marketPrice=5)
            snap = make_snapshot(self.a, GROUP,[PRODUCT],[regular,price],DATE,DATE)
            self.assertEqual((expected,5),(snap['prices'][0]['finish'],snap['prices'][0]['usd']))
            with self.assertRaises(NoQuotes):
                make_snapshot(self.a,GROUP,[PRODUCT],[regular],DATE,DATE)
        self.a['cards'][0]['variants'][0].update(name='No rarity symbol',finish='holo')
        with self.assertRaises(NoQuotes):
            make_snapshot(self.a,GROUP,[PRODUCT],[PRICE],DATE,DATE)

    def test_fraction_padding_still_requires_same_denominator(self):
        from japanese_quotes import NoQuotes
        self.a['cards'][0]['number']['printed']='0227/193'
        snap=make_snapshot(self.a,GROUP,[PRODUCT],[PRICE],DATE,DATE)
        self.assertEqual('0227/193',snap['prices'][0]['number'])
        self.a['cards'][0]['number']['printed']='0227/198'
        with self.assertRaises(NoQuotes):
            make_snapshot(self.a,GROUP,[PRODUCT],[PRICE],DATE,DATE)

    def test_unique_name_can_match_uncoded_sets_but_ambiguity_and_conflicting_codes_cannot(self):
        from japanese_quotes import match_sets
        self.summary.update(englishName='Pokémon 151', printedCode=None)
        group = dict(GROUP, abbreviation='', name='Pokemon 151')
        size, pairs = match_sets(self.index,[group],self.now)
        self.assertEqual(1,len(pairs))
        snapshot = make_snapshot(dict(ARCHIVE, englishName='Pokémon 151',printedCode=None),group,[PRODUCT],[PRICE],DATE,DATE)
        self.assertEqual('',snapshot['setCode'])
        self.index['sets'].append(dict(self.summary,id='japanese/another-151'))
        self.index['setCount']=2
        with self.assertRaises(FeedError):
            match_sets(self.index,[group],self.now)
        with self.assertRaises(FeedError):
            find_group(dict(ARCHIVE,englishName='MEGA Dream ex'),[dict(GROUP,abbreviation='M9a')])

    def test_corrupt_previous_cache_fetched_by_digest_or_rejected(self):
        from japanese_quotes import previous_bundle, write_bundle, PREVIOUS
        from pathlib import Path
        from tempfile import TemporaryDirectory
        files=self.generate()
        with TemporaryDirectory() as temporary:
            cache=Path(temporary)/'jp'
            write_bundle(cache,files)
            (cache/'mega-dream-ex.json').write_text('corrupt')
            calls=[]
            def get(url, limit, missing_ok=False):
                calls.append(url)
                return files[url.rsplit('/',1)[-1]]
            self.assertEqual(files,previous_bundle(PREVIOUS,cache,self.now,True,get))
            self.assertEqual(2,len(calls))
            with self.assertRaises(FeedError):
                previous_bundle(None,cache,self.now,True)

    def test_market_cannot_roll_over_during_the_group_downloads(self):
        from japanese_quotes import generate
        from market_feed import Response
        base = self
        class RollingSource:
            def get(self, path):
                if path == '/last-updated.txt' and path in base.calls:
                    return Response(200, {}, b'2026-12-02T21:05:00Z')
                return base.get(path)
        with self.assertRaisesRegex(FeedError, 'changed during ingestion'):
            generate(RollingSource(), {None: self.index, 'mega-dream-ex': self.a}.__getitem__, self.now)

    def test_atomic_local_output_undisturbed_by_invalid_replacement_and_unrelated_files(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from japanese_quotes import write_bundle, previous_bundle
        files = self.generate()
        with TemporaryDirectory() as root:
            path = Path(root) / 'japanese-prices'
            write_bundle(path, files)
            (path / 'notes.md').write_text('existing')
            with self.assertRaises(FeedError):
                write_bundle(path, files)
            self.assertEqual('existing', (path / 'notes.md').read_text())
            self.assertEqual(files, previous_bundle(None, path, self.now, True))

    def test_structured_print_run_on_standard_label_prevents_unqualified_generic_price(self):
        from japanese_quotes import NoQuotes, market_finish
        for slug, name, number, gid, pid in [('pokemon-vs', "Whitney's Clefable", '014/141', 24180, 615324),
                                             ('red-collection', 'Dwebble','001/066', 23895, 600928)]:
            with self.subTest(slug=slug):
                gid_name = 'Pokémon VS' if slug == 'pokemon-vs' else 'Red Collection'
                archive = dict(self.a, id='japanese/'+slug, englishName=gid_name, printedCode='BW2' if slug=='red-collection' else None,
                               code='BW2' if slug=='red-collection' else 'VS')
                archive['cards']=[dict(CARD, id=number.split('/')[0],set=archive['id'],englishName=name, number={'printed':number},
                    defaultVariant='first-edition-non-holo',variants=[{'id':'first-edition-non-holo','name':'Standard',
                        'role':'standard','finish':'non_holo','edition':'first_edition','editionMark':'first_edition'}])]
                group = dict(GROUP, groupId=gid, name='BW2: Red Collection' if slug=='red-collection' else 'Pokemon VS',
                             abbreviation='BW2' if slug=='red-collection' else '')
                product = dict(PRODUCT, groupId=gid, productId=pid, name=name,
                               extendedData=[{'name':'Number','value':number}])
                generic = dict(PRICE, productId=pid,subTypeName='Normal',marketPrice=34.08)
                with self.assertRaises(NoQuotes):
                    make_snapshot(archive,group,[product],[generic],DATE,DATE)
                if slug=='red-collection':
                    first = dict(PRICE,productId=pid,subTypeName='1st Edition',marketPrice=4.25)
                    row = make_snapshot(archive,group,[product],[generic,first],DATE,DATE)['prices'][0]
                    self.assertEqual(('1st Edition',4.25,600928),(row['finish'],row['usd'],row['productId']))
        self.assertEqual('Unlimited Holofoil',market_finish({'name':'Standard','finish':'holo','printRun':'unlimited'}))
        for extra in [{'edition':'no_rarity'}, {'editionMark':'gold'}, {'printRun':{}},
                      {'edition':'first_edition','printRun':'unlimited'}, {'name':'Unlimited','editionMark':'first_edition'},
                      {'stamp':'30th_anniversary_stamp'}, {'material':'jumbo'}, {'eReaderStrip':'holo_bars'}]:
            self.assertIsNone(market_finish({'name':'Standard','finish':'holo',**extra}))

    def test_published_index_is_authoritative_even_after_interrupted_first_deployment(self):
        from japanese_quotes import previous_bundle, write_bundle, PREVIOUS
        from pathlib import Path
        from tempfile import TemporaryDirectory
        files=self.generate()
        with TemporaryDirectory() as root:
            cache=Path(root)/'japanese'
            write_bundle(cache,files)
            def unpublished(url, limit, missing_ok=False):
                self.assertEqual(PREVIOUS,url)
                if missing_ok:
                    return None
                raise FeedError('HTTP 404')
            self.assertIsNone(previous_bundle(PREVIOUS,cache,self.now,False,unpublished))
            with self.assertRaises(FeedError):
                previous_bundle(PREVIOUS,cache,self.now,True,unpublished)

    def test_explicit_mapping_rebuild_reidentifies_same_source_build(self):
        from japanese_quotes import generate, json_loads, encode
        previous=self.generate()
        self.sources['/tcgplayer/85/24499/prices'].body = encode({'success':True,'errors':[],'results':[dict(PRICE,marketPrice=9)]})
        self.assertEqual(previous,self.generate(previous))
        updated=generate(self,{None:self.index,'mega-dream-ex':self.a}.__getitem__,self.now,previous,rebuild_same_build=True)
        self.assertEqual(9,json_loads(updated['mega-dream-ex.json'])['prices'][0]['usd'])
        self.assertEqual(json_loads(previous['index.json'])['sourceBuildAt'], json_loads(updated['index.json'])['sourceBuildAt'])

    def test_delta_species_suffix_preserves_number_and_does_not_collapse_into_plain_card(self):
        from japanese_quotes import NoQuotes
        self.a['cards'][0]['englishName']='Pikachu δ'
        product=dict(PRODUCT,name='Pikachu (Delta Species) - 227/193')
        plain=dict(PRODUCT,productId=1234,name='Pikachu - 227/193')
        snapshot=make_snapshot(self.a,GROUP,[product,plain],[PRICE,dict(PRICE,productId=1234,marketPrice=99)],DATE,DATE)
        self.assertEqual('Pikachu δ',snapshot['prices'][0]['name'])
        self.assertEqual(665899,snapshot['prices'][0]['productId'])
        with self.assertRaises(NoQuotes):
            make_snapshot(self.a,GROUP,[plain],[dict(PRICE,productId=1234)],DATE,DATE)
