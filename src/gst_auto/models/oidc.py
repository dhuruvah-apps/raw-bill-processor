"""Typed records for signing in through an OpenID Connect identity provider."""
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class OidcConfig:
    """How this deployment talks to its identity provider. It comes from the environment, never from the API, so nobody
    who can change settings can point sign-in at another provider."""

    issuer: str
    client_id: str
    client_secret: str  # empty for a public client
    redirect_uri: str  # the address of GET /auth/oidc/callback, as registered with the provider
    scopes: tuple[str, ...] = ("openid", "email", "profile")
    frontend_url: str = ""  # where the browser goes after signing in; empty: the callback answers with the tokens
    auto_create_domains: frozenset[str] = field(default_factory=frozenset[str])  # e-mail domains whose members get a viewer account


@dataclass(frozen=True, slots=True)
class OidcEndpoints:
    """The addresses the provider publishes at /.well-known/openid-configuration."""

    authorization: str
    token: str
    jwks_uri: str


@dataclass(frozen=True, slots=True)
class OidcIdentity:
    """Who the provider says has signed in, from its verified ID token."""

    issuer: str
    subject: str  # the provider's stable id for the person; an e-mail address can change hands, this does not
    email: str
    email_verified: bool
    name: str = ""
