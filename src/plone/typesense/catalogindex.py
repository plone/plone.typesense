"""The index that takes the place of a catalog index whose data only Typesense has."""

from AccessControl.class_init import InitializeClass
from Acquisition import aq_base
from Acquisition import aq_inner
from Acquisition import aq_parent
from BTrees.IIBTree import IIBucket
from BTrees.IIBTree import IISet
from OFS.SimpleItem import SimpleItem
from Products.PluginIndexes.interfaces import ITransposeQuery
from Products.PluginIndexes.KeywordIndex.KeywordIndex import KeywordIndex
from Products.ZCatalog.query import IndexQuery
from Products.ZCTextIndex.ParseTree import ParseError
from Products.ZCTextIndex.QueryParser import QueryParser
from Products.ZCTextIndex.ZCTextIndex import ZCTextIndex
from zope.component import getUtility
from zope.interface import directlyProvides
from zope.interface import implementedBy
from ZPublisher.HTTPRequest import record

from plone.typesense import log
from plone.typesense.interfaces import ITypesenseManager
from plone.typesense.query import QueryAssembler

from collections import defaultdict
from functools import cached_property

import sys


#: The query option that carries the ``_Answer`` to all replaced indexes of a query.
ANSWER = "typesense_answer"


def _setting(name):
    """GenericSetup compares and changes this setting when it imports a ``catalog.xml``."""

    def read(self):
        return getattr(self.replaced, name)

    def write(self, value):
        setattr(self.replaced, name, value)

    return property(read, write)


class TypesenseIndex(SimpleItem):
    """Stands in for a catalog index and stores nothing.

    Plone checks ``portal_catalog.indexes()`` before it searches, and plone.restapi parses a
    query by the class of the index.  Deleting an index therefore breaks the search page,
    ``plone.api.content.find``, collections and ``@search``.  This index keeps the name, the
    settings and the interfaces of the one it replaces.

    A query that ZCatalog evaluates itself gets the matching records from Typesense.  Without
    an answer nothing matches: ignoring the criterion could show content nobody may see.
    """

    def __init__(self, index):
        # A text index finds its lexicon through the catalog around it.
        index.clear()
        index = aq_base(index)
        self.id = index.id
        self.replaced = index
        directlyProvides(self, ITransposeQuery, implementedBy(type(index)))

    def __getattr__(self, name):
        if name.startswith("_") or name == "replaced":
            raise AttributeError(name)
        return getattr(aq_base(self.replaced), name)

    @property
    def meta_type(self):
        return self.replaced.meta_type

    indexed_attrs = _setting("indexed_attrs")
    _indexed_attrs = _setting("_indexed_attrs")
    _since_field = _setting("_since_field")
    _until_field = _setting("_until_field")
    _properties = _setting("_properties")
    _edit = _setting("_edit")
    _updateProperty = _setting("_updateProperty")

    def getId(self):
        return self.id

    def getIndexSourceNames(self):
        return self.replaced.getIndexSourceNames()

    def getIndexQueryNames(self):
        return (self.id,)

    # -- nothing is stored

    def index_object(self, documentId, obj, threshold=None):
        return 0

    def unindex_object(self, documentId):
        pass

    def clear(self):
        pass

    def getEntryForObject(self, documentId, default=None):
        return default

    def numObjects(self):
        return 0

    def indexSize(self):
        # ZCatalog asks indexes with few values for all of them, to plan queries and to sort.
        return sys.maxsize

    __len__ = indexSize

    # -- queries that ZCatalog evaluates

    def _apply_index(self, request, resultset=None):
        index = self.replaced
        options = (index.query_options, index.operators, index.useOperator)
        record = IndexQuery(request, self.id, *options)
        if record.keys is None:
            return None
        return self.query_index(record, resultset), (self.id,)

    @property
    def query_options(self):
        return (*self.replaced.query_options, ANSWER)

    def make_query(self, query):
        """Attach the answer to the whole query to the criterion of this index.

        ZCatalog calls this before it asks the indexes one by one.  A navigation asks for the few
        pages below a folder that everybody may see: on its own, the second criterion would load
        nearly all records of the site.
        """
        has_separate_options = any(key.startswith(f"{self.id}_") for key in query)
        if self.id not in query or has_separate_options:
            return query
        query = dict(query)
        answer = query.setdefault(ANSWER, _Answer(dict(query)))
        value = query[self.id]
        if isinstance(value, record):
            value = dict(value.__dict__)
        options = value if isinstance(value, dict) else {"query": value}
        query[self.id] = {**options, ANSWER: answer}
        return query

    def getIndexNames(self):
        return (self.id,)

    def query_index(self, record, resultset=None):
        manager = getUtility(ITypesenseManager)
        answer = record.get(ANSWER)
        try:
            if answer is not None and self.id in answer.names:
                return answer.records
            if isinstance(aq_base(self.replaced), ZCTextIndex):
                return self._query_text(manager, " ".join(record.keys))
            return IISet(manager.find_records(self.id, record))
        except ParseError:
            raise
        except Exception:
            if manager.raise_search_exception:
                raise
            log.exception("Typesense did not answer the query for %s, nothing matches.", self.id)
            return IISet()

    def _query_text(self, manager, text):
        if not text:
            return None
        lexicon = self.replaced.__of__(aq_parent(aq_inner(self))).getLexicon()
        return QueryParser(lexicon).parseQuery(text).executeQuery(_Words(manager, self.id))

    def documentToKeyMap(self):
        """Return the sort value of every record."""
        manager = getUtility(ITypesenseManager)
        try:
            return manager.get_sort_values(self.id)
        except Exception:
            if manager.raise_search_exception:
                raise
            log.exception("Typesense did not return %s, the results stay unsorted.", self.id)
            return defaultdict(str)

    # -- values

    def uniqueValues(self, name=None, withLengths=0):
        counts = getUtility(ITypesenseManager).count_values(self.id)
        return sorted(counts.items()) if withLengths else sorted(counts)

    def hasUniqueValuesFor(self, name):
        return name == self.id

    @property
    def _index(self):
        # plone.app.vocabularies reads the tags from here.  plone.app.uuid also looks here first,
        # and has a query for indexes without it.
        if not isinstance(aq_base(self.replaced), KeywordIndex):
            raise AttributeError("_index")
        return self.uniqueValues()


InitializeClass(TypesenseIndex)


class _Answer:
    """The records that match all criteria of a query that Typesense can evaluate together."""

    def __init__(self, query):
        self.query = query

    def __repr__(self):
        # ZCatalog keeps the plan of a query under the text of its values, for every new text.
        return "<answer>"

    @cached_property
    def _part(self):
        manager = getUtility(ITypesenseManager)
        return QueryAssembler(None, manager).get_supported_part(self.query)

    @property
    def names(self):
        return self._part[0]

    @cached_property
    def records(self):
        _names, params, is_text = self._part
        records = getUtility(ITypesenseManager).run_record_search(params, is_text)
        return _ranked(records) if is_text else IISet(records)


def _ranked(records):
    """Return the records with a score that keeps their order."""
    return IIBucket({record: len(records) - n for n, record in enumerate(records)})


class _Words:
    """Looks up the words of a parsed text query, which combines the results itself."""

    def __init__(self, manager, name):
        self.manager = manager
        self.name = name

    def _find(self, text):
        return _ranked(self.manager.find_records(self.name, text))

    def search(self, word):
        return self._find(word)

    def search_glob(self, pattern):
        return self._find(pattern)

    def search_phrase(self, words):
        return self._find('"' + " ".join(words) + '"')


def is_replaced(catalog, name):
    index = catalog._catalog.indexes.get(name)
    return isinstance(aq_base(index), TypesenseIndex)


def replaced_indexes(catalog):
    return {name for name in catalog._catalog.indexes if is_replaced(catalog, name)}
