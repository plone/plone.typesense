"""Errors that tell users what to do."""

from zope.i18n import interpolate, translate

from plone.typesense import _


class LocalizedError(Exception):
    """An error with a message for users, ``str`` returns its English text for the log."""

    #: Message ids, each of them is a line.
    messages = ()

    def __str__(self):
        return self.render(lambda message: interpolate(message, message.mapping))

    def render(self, get_text):
        """Return the message, ``get_text`` returns the text of a message id."""
        return "\n".join(map(get_text, self.messages))


def get_error_text(error, request):
    """Return the message of any error, in the language of the user if there is a translation."""
    if isinstance(error, LocalizedError):
        return error.render(lambda message: translate(message, context=request))
    return translate(
        _("Typesense request failed. Contact the server administrator."), context=request
    )
