"""Which names an indexer uses is read from its code."""

from Acquisition import aq_base
from functools import wraps
from plone.dexterity.content import datify
from plone.indexer import indexer
from zope.interface import Interface

import datetime
import sys
import unittest

from plone.typesense import tests
from plone.typesense.indexer_code import get_used_names

helpers = sys.modules[__name__]


class IBehavior(Interface):
    """Stands for a behavior."""


class Content:
    bonus = property(lambda self: self.commission)

    def get_total(self):
        return self._get_base() + self.bonus

    def _get_base(self):
        return self.salary


class BaseReader:
    def __init__(self, context):
        self.context = context

    @staticmethod
    def read(context):
        return context.salary


class Reader(BaseReader):
    def __call__(self):
        return self.read(self.context)


def helper(obj):
    return obj.salary


def cached(function):
    @wraps(function)
    def wrapper(obj):
        return function(obj)

    return wrapper


def read_loop(obj):
    return [getattr(obj, name) for name in ("grade", "salary")]


def read_inner(obj):
    def inner():
        return obj.salary

    return inner()


@cached
def read_cached(obj):
    return obj.salary


READERS = {
    "an attribute": lambda obj: obj.salary,
    "an unwrapped item": lambda obj: aq_base(obj).salary,
    "a behavior": lambda obj: IBehavior(obj).salary,
    "a method call": lambda obj: obj.salary.lower(),
    "getattr": lambda obj: getattr(obj, "salary", None),
    "a dictionary": lambda obj: obj.__dict__["salary"],
    "a loop": read_loop,
    "a lambda": lambda obj: (lambda: obj.salary)(),
    "an inner function": read_inner,
    "a helper": lambda obj: helper(obj),
    "a helper in a module": lambda obj: helpers.helper(obj),
    "a helper in a nested module": lambda obj: tests.test_indexer_code.helper(obj),
    "a class in a module": lambda obj: helpers.Reader(obj),
    "a decorated function": read_cached,
    "a method of the item": lambda obj: obj.get_total(),
    "a method of the class": Content.get_total,
    "a class with a base class": Reader,
    "an indexer": indexer(Interface)(helper),
}


class TestUsedNames(unittest.TestCase):
    def test_all_ways_to_read_a_field(self):
        for name, reader in READERS.items():
            with self.subTest(name):
                self.assertIn("salary", get_used_names(reader, Content))

    def test_a_property_of_the_item(self):
        self.assertIn("commission", get_used_names(lambda obj: obj.bonus, Content))

    def test_what_is_no_field(self):
        def reader(obj):
            salary = obj.wages
            return datetime.date, helper, salary

        names = get_used_names(reader, Content)
        self.assertIn("wages", names)
        for name in ("date", "helper"):
            self.assertNotIn(name, names)

    def test_functions_of_other_packages_are_not_followed(self):
        self.assertIn("month", get_used_names(datify, Content))
        self.assertNotIn("month", get_used_names(lambda obj: datify(obj), Content))
