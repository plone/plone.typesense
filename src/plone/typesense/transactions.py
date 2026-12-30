"""Keep Typesense in step with the transactions of Plone, it has none of its own."""

from weakref import WeakSet

import transaction
from transaction.interfaces import IDataManagerSavepoint, ISavepointDataManager
from zope.interface import implementer

from plone.typesense.interfaces import IndexingActions


@implementer(IDataManagerSavepoint)
class ChangesSavepoint:
    def __init__(self, changes):
        self.changes = changes
        self.actions = changes.actions.copy()

    def rollback(self):
        self.changes.roll_back(self.actions.copy())


@implementer(ISavepointDataManager)
class TransactionChanges:
    """What Typesense has to learn, or has learned already, about one transaction.

    A search has to find the changes of its own transaction, so documents are sent before it is
    certain that the transaction succeeds.  After a rollback they have to be read again.
    """

    transaction_manager = transaction.manager

    def __init__(self):
        self.actions = IndexingActions()
        self.open_results = WeakSet()
        #: The ids of all documents sent so far, with the paths their content had.
        self.sent = {}
        #: The ids of those that a rollback has made wrong.
        self.outdated = set()
        self.joined = False
        self.hooked = False

    def register(self, before_commit):
        """Take part in the current transaction, if that is not the case yet."""
        current = transaction.get()
        if not self.joined:
            self.joined = True
            current.join(self)
        if not self.hooked:
            self.hooked = True
            current.addBeforeCommitHook(before_commit)

    def take(self):
        """Return the actions to send now, together with what a rollback has made wrong."""
        actions, self.actions = self.actions, IndexingActions()
        outdated, self.outdated = self.outdated, set()
        for uuid, paths in actions.all_paths.items():
            self.sent.setdefault(uuid, set()).update(paths)
        return actions, {uuid: self.sent[uuid] for uuid in outdated}

    def roll_back(self, actions):
        self.actions = actions
        self.outdated = set(self.sent)

    def savepoint(self):
        return ChangesSavepoint(self)

    def abort(self, transaction):
        # A savepoint older than the first change also ends up here.
        self.roll_back(IndexingActions())
        self.joined = False

    tpc_abort = abort

    def tpc_begin(self, transaction):
        pass

    commit = tpc_vote = tpc_finish = tpc_begin

    def sortKey(self):
        return "~plone.typesense"
