"""Catalog queries as Plone sends them, to compare portal_catalog with Typesense.

The parity tests and ``benchmarks/`` share them.  Every value comes from the content of the
site, so the same site gives the same queries whichever engine answers them.
"""

import re
from collections import Counter

from DateTime import DateTime
from Products.CMFPlone.browser.search import munge_search_term

NOW = DateTime("2026/12/27 12:00:00 UTC")


def _words(brains):
    """Words of the titles, by how many titles contain them, the most frequent first."""
    counts = Counter()
    for brain in brains:
        counts.update({w for w in re.findall(r"\w+", brain.Title.lower()) if len(w) > 2})
    return [word for word, _count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def text_queries(brains):
    words = _words(brains)
    frequent, common, rare = words[0], words[len(words) // 20], words[-1]
    two_words = next(b.Title for b in brains if len(re.findall(r"\w{4,}", b.Title)) == 2)
    hyphen = next((b.Title for b in brains if re.search(r"\w-\w", b.Title)), two_words)
    umlaut = next((w for w in words if re.search("[äöü]", w)), frequent)
    first, second = re.findall(r"\w{4,}", two_words)
    terms = {
        "frequent word": frequent,
        "common word": common,
        "rare word": rare,
        "word nobody uses": "xyzzyqwertz",
        "umlaut": umlaut,
        "umlaut typed without dots": umlaut.translate(str.maketrans("äöü", "aou")),
        "upper case": common.upper(),
        "word start": f"{common[:4]}*",
        "short word start": f"{common[:2]}*",
        "whole word only": common[:4],
        "search page": munge_search_term(two_words),
        "search page, last word half typed": munge_search_term(two_words[:-2]),
        "search page, hyphen": munge_search_term(hyphen),
        "all words": f"{first} {second}",
        "AND": f"{first} AND {second}",
        "OR": f"{first} OR {rare}",
        "NOT": f"{first} AND NOT {second}",
        "phrase": f'"{two_words}"',
        "phrase in the wrong order": f'"{second} {first}"',
        "group": f"({first} OR {rare}) AND {second}",
        "word start before another word": f"{first[:4]}* AND {second}",
    }
    queries = {f"SearchableText: {name}": {"SearchableText": term} for name, term in terms.items()}
    queries |= {
        "Title: one word": {"Title": first},
        "Title: word start": {"Title": f"{first[:4]}*"},
        "Title: whole title": {"Title": two_words},
        "Title: part of a word": {"Title": first[1:]},
        "Title and SearchableText": {"Title": first, "SearchableText": second},
        "Description: common word": {"Description": _description_word(brains)},
    }
    return queries


def _description_word(brains):
    counts = Counter()
    for brain in brains:
        counts.update(set(re.findall(r"\w{5,}", (brain.Description or "").lower())))
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return ranked[len(ranked) // 20][0]


def _folders(brains, site_path):
    """A path with many items below it, one per depth."""
    below = Counter()
    for brain in brains:
        parts = brain.getPath()[len(site_path) :].strip("/").split("/")
        for depth in range(1, len(parts)):
            below["/".join(parts[:depth])] += 1
    folders = {}
    for path, _count in sorted(below.items(), key=lambda item: (-item[1], item[0])):
        folders.setdefault(path.count("/"), f"{site_path}/{path}")
    return [folders[depth] for depth in sorted(folders)]


def filter_queries(brains, site_path):
    subjects = Counter(tag for brain in brains for tag in brain.Subject or ())
    tags = [tag for tag, _count in sorted(subjects.items(), key=lambda item: (-item[1], item[0]))]
    types = sorted({brain.portal_type for brain in brains} - {"Plone Site"})
    folders = _folders(brains, site_path)
    deep = folders[-1]
    some = brains[len(brains) // 2]
    page = "plone.app.contenttypes.interfaces.INewsItem"
    image = "plone.app.contenttypes.behaviors.leadimage.ILeadImage"
    queries = {
        "portal_type": {"portal_type": types[0]},
        "portal_type: several": {"portal_type": types[:3]},
        "portal_type: not": {"portal_type": {"not": types[:2]}},
        "portal_type: unknown": {"portal_type": "No Such Type"},
        "portal_type: other case": {"portal_type": types[0].lower()},
        "portal_type: empty list": {"portal_type": []},
        "portal_type: None": {"portal_type": None, "review_state": "published"},
        "review_state": {"review_state": "published"},
        "Subject": {"Subject": tags[0]},
        "Subject: any of": {"Subject": {"query": tags[:2], "operator": "or"}},
        "Subject: all of": {"Subject": {"query": tags[:2], "operator": "and"}},
        "Subject: not": {"Subject": {"not": tags[0]}},
        "Subject: not several": {"Subject": {"not": tags[:2]}},
        "Subject: not an unknown one": {"Subject": {"not": "No Such Tag"}},
        "Subject: not, empty list": {"Subject": {"not": []}},
        "Subject: not, with a type": {"Subject": {"not": tags[0]}, "portal_type": types[:3]},
        "Subject: not, in a section": {"Subject": {"not": tags[0]}, "path": folders[0]},
        "expires: not": {"expires": {"not": some.expires}},
        "Subject: one but not the other": {"Subject": {"query": tags[0], "not": tags[1]}},
        "Subject: part of a tag": {"Subject": tags[0][:4]},
        "object_provides": {"object_provides": page},
        "object_provides: all of": {
            "object_provides": {"query": [page, image], "operator": "and"}
        },
        "UID": {"UID": some.UID},
        "UID: several": {"UID": [brain.UID for brain in brains[:5]]},
        "getId": {"getId": some.getId},
        "Creator": {"Creator": some.Creator},
        "is_folderish": {"is_folderish": True},
        "exclude_from_nav: false": {"exclude_from_nav": False},
        "effective: since": {"effective": {"query": NOW - 365, "range": "min"}},
        "effective: until": {"effective": {"query": NOW - 365, "range": "max"}},
        "effective: between": {"effective": {"query": (NOW - 730, NOW - 365), "range": "min:max"}},
        "created: this year": {"created": {"query": NOW - 400, "range": "min"}},
        "expires: set": {"expires": {"query": DateTime(2100, 1, 1), "range": "max"}},
        "events: upcoming": {"end": {"query": NOW, "range": "min"}, "portal_type": "Event"},
        "events: past": {"end": {"query": NOW, "range": "max"}},
        "sortable_title: from m": {"sortable_title": {"query": "m", "range": "min"}},
        "path: section": {"path": folders[0]},
        "path: children": {"path": {"query": folders[0], "depth": 1}},
        "path: two levels": {"path": {"query": folders[0], "depth": 2}},
        "path: the item itself": {"path": {"query": deep, "depth": 0}},
        "path: two sections": {"path": {"query": [folders[0], deep], "depth": -1}},
        "path: navigation tree": {"path": {"query": deep, "navtree": True}},
        "path: navigation tree below the root": {
            "path": {"query": deep, "navtree": True, "navtree_start": 2}
        },
        "path: breadcrumbs": {"path": {"query": deep, "navtree": True, "depth": 0}},
        "path: unknown": {"path": f"{site_path}/no/such/path"},
        "path: section with a similar name": {"path": folders[0].rstrip("n")},
    }
    return queries


def mixed_queries(brains, site_path):
    words = _words(brains)
    common = words[len(words) // 20]
    subjects = Counter(tag for brain in brains for tag in brain.Subject or ())
    tag = min(subjects.items(), key=lambda item: (-item[1], item[0]))[0]
    section = _folders(brains, site_path)[0]
    return {
        "search in a section": {"SearchableText": f"{words[0]}*", "path": section},
        "search with a type": {"SearchableText": f"{common}*", "portal_type": "News Item"},
        "search with a tag": {"SearchableText": f"{words[0]}*", "Subject": tag},
        "search without a tag": {"SearchableText": f"{words[0]}*", "Subject": {"not": tag}},
        "search without a tag in a section": {
            "SearchableText": f"{words[0]}*",
            "Subject": {"not": tag},
            "path": section,
        },
        "search, newest first": {
            "SearchableText": f"{common}*",
            "sort_on": "effective",
            "sort_order": "reverse",
        },
        "search, by title": {"SearchableText": f"{common}*", "sort_on": "sortable_title"},
        "search, by position": {
            "SearchableText": f"{words[0]}*",
            "path": {"query": section, "depth": 1},
            "sort_on": "getObjPositionInParent",
        },
        "listing by title": {
            "path": {"query": section, "depth": 1},
            "sort_on": "sortable_title",
        },
        "listing by title, second page": {
            "path": section,
            "sort_on": "sortable_title",
            "b_start": 20,
            "b_size": 20,
        },
        "listing of the newest five": {
            "portal_type": "News Item",
            "sort_on": "effective",
            "sort_order": "descending",
            "sort_limit": 5,
        },
        "listing by two indexes": {
            "path": section,
            "sort_on": ("portal_type", "sortable_title"),
        },
        "text and a path without its start": {
            "SearchableText": f"{words[0]}*",
            "path": {"query": section.rsplit("/", 1)[1], "level": -1},
        },
        "titles from m on in a section, by position": {
            "path": section,
            "sortable_title": {"query": "m", "range": "min"},
            "sort_on": "getObjPositionInParent",
        },
        "navigation": {
            "path": {"query": section, "depth": 1},
            "is_default_page": False,
            "exclude_from_nav": False,
            "sort_on": "getObjPositionInParent",
        },
    }


def build_queries(brains, site_path):
    """``{name: query}`` for the content of a site, given all its brains ordered by path."""
    return (
        text_queries(brains)
        | filter_queries(brains, site_path)
        | mixed_queries(brains, site_path)
    )
