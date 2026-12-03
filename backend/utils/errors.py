"""
Errors a service raises on purpose, so a route can turn each one into the right HTTP answer.
"""


class EmailAlreadyRegistered(Exception):
    """An account with this email address already exists."""


class InvalidCredentials(Exception):
    """The email or the password is wrong, or the account is switched off. The caller is never told which."""
