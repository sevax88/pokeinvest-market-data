import unittest

from japanese_quotes import group_candidates
from japanese_set_aliases import has_title_alias


class JapaneseSetAliasTests(unittest.TestCase):
    def test_alternate_translation_requires_both_codes_and_both_titles(self):
        args = ['SV8a', 'sv8A', 'Terastal Festival ex', 'SV8a: Terastal Fest ex']
        self.assertTrue(has_title_alias(*args))
        for i, replacement in enumerate(['SV8', '', 'Another expansion', 'SV8a: Another expansion']):
            other = args.copy()
            other[i] = replacement
            with self.subTest(i=i):
                self.assertFalse(has_title_alias(*other))

    def test_black_bolt_and_white_flare_are_distinct_japanese_groups(self):
        archive = {'catalog': 'japanese', 'language': 'ja', 'printedCode': 'SV11B', 'englishName': 'Japanese Black Bolt'}
        black = {'categoryId': 85, 'groupId': 24349, 'abbreviation': 'SV11B', 'name': 'SV11B: Black Bolt'}
        white = {'categoryId': 85, 'groupId': 24350, 'abbreviation': 'SV11W', 'name': 'SV11W: White Flare'}
        self.assertEqual(group_candidates(archive, [white, {**black, 'categoryId': 3}, black]), [black])
        self.assertEqual(group_candidates({**archive, 'printedCode': 'SV11W', 'englishName': 'Japanese White Flare'},
                                          [white, black]), [white])

    def test_shared_code_alone_cannot_match_a_different_pokemon_starter_deck(self):
        self.assertFalse(has_title_alias('SVAW', 'SVAW', 'Quaxly & Mimikyu ex Starter Set ex',
                                         'SV: ex Starter Set Fuecoco & Ampharos ex'))
