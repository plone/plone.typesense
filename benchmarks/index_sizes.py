"""Print how much of the database each catalog index takes.

    zconsole run <zope.conf> benchmarks/index_sizes.py <site id>
"""

import sys

from ZODB.serialize import referencesf


def _is_index_data(cls):
    module = cls.__module__
    return module.startswith(("BTrees", "Products.ZCTextIndex", "Products.PluginIndexes"))


def size_of(root):
    """Pickle bytes and object count of ``root`` and the index data only it refers to."""
    connection = root._p_jar
    seen, todo, total = {root._p_oid}, [root._p_oid], 0
    while todo:
        oid = todo.pop()
        data, _serial = connection._storage.load(oid)
        total += len(data)
        for reference in referencesf(data):
            if reference in seen:
                continue
            seen.add(reference)
            if _is_index_data(type(connection.get(reference))):
                todo.append(reference)
    return total, len(seen)


def index_sizes(catalog):
    sizes = {}
    for name, index in catalog._catalog.indexes.items():
        if index._p_oid is None or not hasattr(index, "index_object"):
            continue
        sizes[name] = (*size_of(index), index.meta_type)
    metadata = (*size_of(catalog._catalog.data), "metadata of all brains")
    return sizes, metadata


def report(catalog):
    sizes, metadata = index_sizes(catalog)
    total = sum(size for size, _count, _type in sizes.values())
    print(f"{'index':28} {'type':22} {'KiB':>9} {'objects':>8} {'share':>6}")
    for name, (size, count, meta_type) in sorted(sizes.items(), key=lambda item: -item[1][0]):
        print(f"{name:28} {meta_type:22} {size / 1024:9.1f} {count:8} {size / total:6.1%}")
    print(f"{'all indexes':51} {total / 1024:9.1f}")
    print(f"{'metadata':51} {metadata[0] / 1024:9.1f} {metadata[1]:8}")


if __name__ == "__main__":
    report(app[sys.argv[-1]].portal_catalog)  # noqa: F821 - zconsole provides app
