"""Restrict OIDC endpoints to the configured authentication origin."""

from urllib.parse import urlsplit

from harmony_client.results import ConfigurationError


def trusted_endpoint(issuer: str, value: object) -> str:
    if not isinstance(value, str) or not value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ConfigurationError("Authentication endpoints must use the configured authentication origin.")
    origin, endpoint = urlsplit(issuer), urlsplit(value)
    if (
        (endpoint.scheme, endpoint.hostname, endpoint.port) != (origin.scheme, origin.hostname, origin.port)
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.query
        or endpoint.fragment
    ):
        raise ConfigurationError("Authentication endpoints must use the configured authentication origin.")
    return value
