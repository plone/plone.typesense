"""Private fields of items, for a browser that has found the items in Typesense."""

from AccessControl import Unauthorized
from AccessControl.security import checkPermission
from plone.restapi.interfaces import IFieldSerializer
from plone.restapi.services import Service
from zExceptions import BadRequest, NotFound
from zope.component import queryMultiAdapter
from zope.i18n import translate

from plone import api
from plone.typesense import _
from plone.typesense.read_permissions import PRIVATE_FIELDS, get_restricted_fields


class PrivateFields(Service):
    """GET @private-fields?UID:list=<uid>&UID:list=<uid>

    Each item names its private fields, and has the values of those the user may read.
    """

    def reply(self):
        self.request.response.setHeader("Cache-Control", "private, no-store")
        uids = self.request.form.get("UID") or []
        uids = [uids] if isinstance(uids, str) else uids
        if not uids:
            raise BadRequest(translate(_("The parameter UID is missing."), context=self.request))
        catalog = api.portal.get_tool("portal_catalog")
        brains = {brain.UID: brain for brain in catalog.searchResults(UID=uids)}
        items = [self._get_item(uid, brains[uid]) for uid in dict.fromkeys(uids) if uid in brains]
        return {
            "@id": f"{self.context.absolute_url()}/@private-fields",
            "items": [item for item in items if item is not None],
        }

    def _get_item(self, uid, brain):
        try:
            obj = brain.getObject()
        except (AttributeError, KeyError, NotFound, Unauthorized):
            return None
        fields = get_restricted_fields(obj)
        item = {
            "@id": obj.absolute_url(),
            "UID": uid,
            PRIVATE_FIELDS: sorted({name for _schema, name, _permission in fields}),
        }
        for schema, name, permission in fields:
            if name in schema and checkPermission(permission, obj):
                # A behavior without a form can have attributes that are no fields.
                serializer = queryMultiAdapter((schema[name], obj, self.request), IFieldSerializer)
                if serializer is not None:
                    item[name] = serializer()
        return item
