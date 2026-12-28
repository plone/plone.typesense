"""Find out which fields an indexer reads, from its code.

A profile is often imported before the site has any item to try an indexer with.
"""

from Acquisition import aq_base
from inspect import isfunction, unwrap
from plone.indexer.interfaces import IIndexer
from types import CodeType, ModuleType
from zope.component import getSiteManager
from zope.interface import providedBy

import dis
import sys

_ALLOWED = "__allowed_private_fields__"


def allow_private_fields(*names):
    """Declare that everybody may know what an indexer makes of these private fields.

    Put it below ``@indexer``::

        @indexer(IPerson)
        @allow_private_fields("salary")
        def has_salary(obj):
            return bool(obj.salary)
    """

    def mark(function):
        setattr(function, _ALLOWED, frozenset(names))
        return function

    return mark


def get_allowed_fields(indexer):
    """Return the names given to ``allow_private_fields``."""
    return getattr(getattr(indexer, "callable", indexer), _ALLOWED, frozenset())


def find_indexer(item, catalog, name):
    """Return what gives an index or a metadata column its value: an indexer or a method."""
    interfaces = (providedBy(item), providedBy(catalog))
    indexer = getSiteManager().adapters.lookup(interfaces, IIndexer, name)
    return indexer or getattr(type(aq_base(item)), name, None)


def get_source_names(index):
    """Return the names of the attributes and indexers that an index reads."""
    return set(getattr(index, "getIndexSourceNames", tuple)() or [index.getId()])


def get_used_names(indexer, content_class):
    """Return the names of all attributes and all strings in the code of an indexer.

    This follows functions and classes of the same package, also through a module such as
    ``helpers.read(obj)``, and methods that the content class has from this package or its own. It
    misses names that are put together at runtime, what a function imports itself, methods of other
    objects, and what other packages read.
    """
    names, seen = set(), set()
    class_package = _get_package(content_class.__module__)
    pending = [*_get_functions(getattr(indexer, "callable", indexer))]
    while pending:
        function = pending.pop()
        if function in seen:
            continue
        seen.add(function)
        attributes, strings, used_items = _read_code(function.__code__, function.__globals__)
        names |= attributes | strings
        package = _get_package(function.__module__)
        for used in used_items:
            if _get_package(getattr(used, "__module__", None)) == package:
                pending += _get_functions(used)
        for name in attributes:
            pending += [
                method
                for method in _get_functions(getattr(content_class, name, None))
                if _get_package(method.__module__) in (package, class_package)
            ]
    return names


def _get_functions(item):
    """Return the Python functions behind a function, a property, a method or a class."""
    if isinstance(item, type):
        package = _get_package(item.__module__)
        bases = [base for base in item.__mro__ if _get_package(base.__module__) == package]
        members = [member for base in bases for member in vars(base).values()]
        return [
            function
            for member in members
            if not isinstance(member, type)
            for function in _get_functions(member)
        ]
    if isinstance(item, property):
        item = item.fget
    item = getattr(item, "__func__", item)
    item = unwrap(item) if callable(item) else item
    return [item] if isfunction(item) else []


def _read_code(code, module_globals):
    """Return the attributes, the strings and the global objects that a piece of code uses."""
    attributes, strings, used_items = set(), set(), []
    owner = None
    for instruction in dis.get_instructions(code):
        name, module = instruction.argval, owner
        owner = None
        if instruction.opname in ("LOAD_ATTR", "LOAD_METHOD", "LOAD_SUPER_ATTR"):
            if isinstance(module, ModuleType):
                # The "date" of "datetime.date" is no field.
                owner = getattr(module, name, None)
                used_items.append(owner)
            else:
                attributes.add(name)
        elif instruction.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
            owner = module_globals.get(name)
            used_items.append(owner)
    for constant in _flatten(code.co_consts):
        if isinstance(constant, str):
            strings.add(constant)
        elif isinstance(constant, CodeType):
            more_attributes, more_strings, more_items = _read_code(constant, module_globals)
            attributes |= more_attributes
            strings |= more_strings
            used_items += more_items
    return attributes, strings, used_items


def _flatten(constants):
    for constant in constants:
        if isinstance(constant, (tuple, frozenset)):
            yield from _flatten(constant)
        else:
            yield constant


def _get_package(module_name):
    """Return the outermost package that is not just a namespace, such as ``my.addon``."""
    parts = (module_name or "").split(".")
    for end in range(1, len(parts) + 1):
        name = ".".join(parts[:end])
        if getattr(sys.modules.get(name), "__file__", None):
            return name
    return module_name
