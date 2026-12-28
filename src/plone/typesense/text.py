"""Translate the queries of a ZCTextIndex, such as ``"new york" AND bagel* AND NOT cheese``."""

import re
import unicodedata

from Products.ZCTextIndex.ParseTree import ParseError
from Products.ZCTextIndex.QueryParser import QueryParser

from plone.typesense.interfaces import Unsupported

#: The ASCII characters Plone splits words at, the schema makes Typesense do the same.
WORD_SEPARATORS = "-./@:,;()[]{}'\"&+#=!?*%$|<>~^`\\"

#: Typesense removes other punctuation and joins the words around it: l’eau becomes leau.
_OTHER_PUNCTUATION = re.compile(r"(?<=\w)([^\w\s\x00-\x7f]+)(?=\w)")


def separate_words(text):
    """Return ``text`` with a space after punctuation Typesense does not split at."""
    return _OTHER_PUNCTUATION.sub(r"\1 ", unicodedata.normalize("NFKC", text))


#: Typesense forgets the positions of all words after the first 65,535 of a text.  A PDF file can
#: have more, so phrases in it are only found if the text is sent in parts.
WORDS_PER_PART = 50_000

#: The words a part repeats from the one before, for phrases that would be cut in two.
REPEATED_WORDS = 50


def split_long_text(text):
    """Return ``text`` as a list of parts that are short enough for Typesense."""
    starts = [word.start() for word in re.finditer(r"\w+", text)]
    if len(starts) <= WORDS_PER_PART:
        return [text]
    firsts = range(0, len(starts) - REPEATED_WORDS, WORDS_PER_PART - REPEATED_WORDS)
    ends = [*starts, len(text)]
    return [text[starts[n] : ends[min(n + WORDS_PER_PART, len(starts))]] for n in firsts]


def _decode(word):
    return word.decode("utf-8") if isinstance(word, bytes) else word


def _word(node):
    """Return the word of a node, with a ``*`` at the end if the node only has its start."""
    word = _decode(node.getValue())
    if set("*?") & set(word[:-1]) or word.endswith("?"):
        raise ParseError(f"Wildcards only work at the end of a word: {word}")
    return word


class TextSearch:
    """The query of one text index.

    ``q`` takes the words to rank the results by.  Typesense only completes the last word of
    ``q``, so all other word starts become filters.
    """

    def __init__(self, field, lexicon, text):
        self.field = field
        tree = QueryParser(lexicon).parseQuery(text)
        nodes = tree.getValue() if tree.nodeType() == "AND" else [tree]
        self.words = []
        self.phrases = []
        self.excluded_phrases = []
        self.filters = []
        for node in nodes:
            self._add(node)

    def _add(self, node):
        kind = node.nodeType()
        if kind in ("ATOM", "GLOB"):
            self.words.append(_word(node))
        elif kind == "PHRASE":
            self.phrases.append(_phrase(node))
        elif kind == "NOT" and node.getValue().nodeType() == "PHRASE":
            self.excluded_phrases.append(_phrase(node.getValue()))
        else:
            self.filters.append(self._condition(node))

    def _condition(self, node):
        kind = node.nodeType()
        if kind in ("ATOM", "GLOB"):
            return f"{self.field}:{_word(node)}"
        if kind == "NOT" and node.getValue().nodeType() in ("ATOM", "GLOB"):
            return f"{self.field}:!{_word(node.getValue())}"
        if kind in ("AND", "OR"):
            joiner = " && " if kind == "AND" else " || "
            return "(" + joiner.join(self._condition(child) for child in node.getValue()) + ")"
        raise Unsupported(f"{kind} within a group")

    def as_filter(self):
        if self.phrases or self.excluded_phrases:
            raise Unsupported("phrase in a filter")
        return " && ".join([*(f"{self.field}:{word}" for word in self.words), *self.filters])

    def as_query(self):
        starts = [word for word in self.words if word.endswith("*")]
        terms = [*self.phrases, *(word for word in self.words if not word.endswith("*"))]
        terms += [word.rstrip("*") for word in starts[-1:]]
        filters = [f"{self.field}:{word}" for word in starts[:-1]] + self.filters
        terms += [f"-{phrase}" for phrase in self.excluded_phrases]
        params = {
            "q": " ".join(terms) or "*",
            "query_by": self.field,
            "prefix": bool(starts),
            "num_typos": 0,
            "drop_tokens_threshold": 0,
        }
        if self.field == "SearchableText" and self.words:
            in_title = " && ".join(f"Title:{word}" for word in self.words)
            params["sort_by"] = f"_eval({in_title}):desc,_text_match:desc"
        if filters:
            params["filter_by"] = " && ".join(filters)
        return params


def _phrase(node):
    return '"' + " ".join(_decode(word) for word in node.getValue()) + '"'
