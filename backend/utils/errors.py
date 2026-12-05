"""
Errors a service raises on purpose, so a route can turn each one into the right HTTP answer.
"""


class EmailAlreadyRegistered(Exception):
    """An account with this email address already exists."""


class InvalidCredentials(Exception):
    """The email or the password is wrong, or the account is switched off. The caller is never told which."""


class TallyUnavailableError(Exception):
    """Tally did not answer (not running, no company open, timed out, or an HTTP error). After a timeout on a create the
    order may or may not exist: look it up before sending it again (TallyIntegration.create_order already does)."""


class TallyResponseError(Exception):
    """Tally answered, but the answer cannot be read or says the request itself failed (not a refused order)."""
