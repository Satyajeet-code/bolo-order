"""
The registry of outbox handlers: which function runs a job of a given target and action.

main.py registers them at startup, for example register_handler("whatsapp", "confirm", handle_confirm). A handler gets
the outbox row and the request id of the run, and answers Ok, Retryable or Permanent (services/outbox/types.py). It
opens its own short database connections and never holds one while it calls an outside API.
"""

from collections.abc import Awaitable, Callable

from services.outbox.types import Action, HandlerResult, OutboxRow, Target

Handler = Callable[[OutboxRow, str], Awaitable[HandlerResult]]
_HANDLERS: dict[tuple[str, str], Handler] = {}


def register_handler(target: Target, action: Action, fn: Handler) -> None:
    """Registers the handler of one kind of job. A second handler for the same kind is a mistake, so it raises."""
    key = (target, action)
    if key in _HANDLERS:
        raise ValueError(f"handler already registered for {key}")
    _HANDLERS[key] = fn


def get_handler(target: str, action: str) -> Handler:
    """The handler of this kind of job. Raises KeyError when there is none."""
    return _HANDLERS[(target, action)]
