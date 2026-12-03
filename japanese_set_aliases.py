"""Verified alternate English titles for Japanese expansions in TCGplayer's Japanese catalog."""
import unicodedata


def _key(value):
    return ' '.join(unicodedata.normalize('NFKC', value or '').replace('’', "'").casefold().split())


# Entries use the full provider title, including its series prefix when present.
_ALIASES = {
    ('cp1', 'magma vs aqua double crisis', 'cp1: magma gang vs aqua gang: double crisis'),
    ('m6a', '30th celebration', 'm6a: mega expansion 30th celebration'),
    ('mbd', 'mega diancie ex starter set mega', 'mbd: mega starter set mega diancie ex'),
    ('s2a', 'explosive flame walker', 's2a: explosive walker'),
    ('s5a', 'matchless fighters', 's5a: peerless fighters'),
    ('sm11', 'miracle twins', 'sm11: miracle twin'),
    ('sm12a', 'tag all stars', 'sm12a: tag team gx: tag all stars'),
    ('sv11b', 'japanese black bolt', 'sv11b: black bolt'),
    ('sv11w', 'japanese white flare', 'sv11w: white flare'),
    ('sv6', 'mask of change', 'sv6: transformation mask'),
    ('sv8a', 'terastal festival ex', 'sv8a: terastal fest ex'),
    ('sv9a', 'hot wind arena', 'sv9a: heat wave arena'),
    ('svb', 'premium trainer box ex', 'sv: premium trainer box ex'),
    ('xy', 'the best of xy', 'sm: the best of xy'),
}


def has_title_alias(archive_code, provider_code, archive_title, provider_title):
    code = _key(archive_code)
    return bool(code) and code == _key(provider_code) and (code, _key(archive_title), _key(provider_title)) in _ALIASES
