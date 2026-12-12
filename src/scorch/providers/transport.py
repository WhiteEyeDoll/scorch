"""Transport rules every provider's HTTP client shares."""

from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

_DEFAULT_PORTS = {"http": 80, "https": 443}


def environment_proxy(url: str) -> str | None:
    """The environment's proxy for ``url``'s scheme, or None when there is
    none or ``NO_PROXY`` exempts the host.

    Providers read proxies only through this, never through a client's own
    ``trust_env``, which would also send ``.netrc`` credentials to the origin.
    A ``NO_PROXY`` entry may name the host alone or the host and the effective
    port; an IPv6 host keeps its brackets beside a port, so that another
    address cannot pass for ``host:port``.
    """
    parts = urlsplit(url)
    host = parts.hostname
    if host is None:
        return None
    port = parts.port or _DEFAULT_PORTS.get(parts.scheme)
    bracketed = f"[{host}]" if ":" in host else host
    if proxy_bypass(host) or proxy_bypass(f"{bracketed}:{port}"):
        return None
    return getproxies().get(parts.scheme) or None


class RedirectRefusedError(Exception):
    """A redirect answered a request. A provider's transport raises it before
    following one, so credentials and changes never go to another address,
    and its request boundary reports ``redirect_rejected``: for a change
    already sent, with an unknown outcome."""
