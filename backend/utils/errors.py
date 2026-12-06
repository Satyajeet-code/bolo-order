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


class NotReadBack(Exception):
    """The order as it is now was not read back to the salesman: it was never read back, or it changed after the
    read-back. An order is posted only after the sentence of exactly this order was given to him."""


class ApprovalPending(Exception):
    """The call's order is held for the owner's decision: it cannot be changed, started again or posted meanwhile."""


class ApprovalNotNeeded(Exception):
    """The order fits the shop's credit limit (or is not a draft), so there is nothing for the owner to approve."""


class ApprovalNotFound(Exception):
    """There is no approval with this id in the owner's distribution."""


class ApprovalAlreadyDecided(Exception):
    """The approval was already rejected, or it expired: it can no longer be decided."""


class NeedsApproval(Exception):
    """The order does not fit in the shop's credit limit, so only the owner may let it through."""


class NotEnoughStock(Exception):
    """A product of the order is no longer available in the packets the order has (stock changed since it was set)."""


class TallyRejected(Exception):
    """Tally refused the order and said why (a shop or a product it does not have). It was not created."""


class NoPreviousOrder(Exception):
    """The shop has no earlier live order in Tally to copy."""


class OrderToCancelNotFound(Exception):
    """The salesman has no posted order with this number, or none at all. Another salesman's order gives this too."""


class OrderAlreadyCancelled(Exception):
    """The order named was cancelled before, so there is nothing to ask."""


class CancelNotConfirmed(Exception):
    """The cancel question for this order was not asked in this call, so the salesman has not heard which order goes."""


class TallyCancelFailed(Exception):
    """Tally did not cancel the order (it is not there, or still live after the cancel). Our order stays posted."""


class DashboardUnavailable(Exception):
    """The dashboard could not be read (the database did not answer). Nothing was changed: it is only a read."""


class ReconciliationUnavailable(Exception):
    """The comparison with Tally could not be saved or read (the database did not answer). Nothing in Tally changed."""


class CostUnavailable(Exception):
    """The cost could not be read (the database did not answer). Nothing was changed: it is only a read."""


class AliasUnavailable(Exception):
    """The nicknames could not be read or saved (the database did not answer). Nothing was changed."""


class AliasTargetUnknown(Exception):
    """The shop or product a nickname was meant for is not in Tally, so the nickname would find nothing."""


class AliasAlreadyExists(Exception):
    """The distribution already has this nickname for this kind: one nickname has one meaning."""


class AliasNotFound(Exception):
    """The distribution has no nickname with this id (another distribution's nickname gives this too)."""


class OrderNotSaved(Exception):
    """The order could not be written to the database (it did not answer in time, or refused). Nothing was saved."""


class TallyResponseError(Exception):
    """Tally answered, but the answer cannot be read or says the request itself failed (not a refused order)."""
