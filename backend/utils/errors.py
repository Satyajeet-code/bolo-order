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


class UnknownProduct(Exception):
    """A product name that is not a stock item in Tally. The name must be one that find_product returned."""


class UnknownShop(Exception):
    """A shop name that is not a customer in Tally. The name must be one that find_shop returned."""


class NoOrderStarted(Exception):
    """The voice call has no draft order yet: start_order has not been called (or it failed)."""


class OrderHasItems(Exception):
    """The draft already has items, so it cannot be moved to another shop: they were priced for the first one."""


class EmptyOrder(Exception):
    """The draft has no items, so there is nothing to read back."""


class LineNotOnOrder(Exception):
    """The product is not on the draft, so there is nothing to remove."""


class NoPrice(Exception):
    """The product has no Standard Selling Price in Tally on the order date, so no price can be given. Never guessed."""


class TooManyLines(Exception):
    """The draft already has the most products one order may have."""


class OrderNotSaved(Exception):
    """The order could not be written to the database (it did not answer in time, or refused). Nothing was saved."""


class TallyResponseError(Exception):
    """Tally answered, but the answer cannot be read or says the request itself failed (not a refused order)."""
