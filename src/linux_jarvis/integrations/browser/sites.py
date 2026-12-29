"""Site permission lookup: the tab host decides the site's line in apps.toml (plan 1884-1889).

``[sites]`` lists hosts such as "meubanco.com.br" or "mail.google.com". A tab on
"internetbanking.meubanco.com.br" must get the bank's line, so the lookup goes from the
most specific host to its parent domains and stops at the registrable domain (never at
"com.br" or "com"). The most specific listed host wins.

Policy owns the decision; this is the lookup it should use (see
docs/dev/requests/integrations-browser-vault.md).
"""

from __future__ import annotations

from collections.abc import Mapping

#: Two-label public suffixes that matter here (Brazil and the usual ones).
#: shortcut: a short list, not the Public Suffix List; evolve to the PSL (publicsuffix2)
#: if sites under other two-label suffixes show up.
_TWO_LABEL_SUFFIXES = frozenset(
    {
        "com.br", "net.br", "org.br", "gov.br", "edu.br", "jus.br", "mil.br", "art.br", "blog.br", "app.br",
        "co.uk", "org.uk", "gov.uk", "ac.uk", "com.au", "net.au", "org.au", "co.jp", "co.nz", "com.mx",
        "com.ar", "com.pt", "co.za", "com.cn", "com.tr", "co.in", "co.kr",
    }
)  # fmt: skip


def normalize(host: str) -> str:
    return host.strip().rstrip(".").lower()


def site_keys(host: str | None) -> list[str]:
    """``a.b.example.com.br`` -> [a.b.example.com.br, b.example.com.br, example.com.br]."""
    if not host:
        return []
    host = normalize(host)
    labels = host.split(".")
    if len(labels) < 2 or all(part.isdigit() for part in labels):
        return [host]  # "localhost" or an IPv4 address: only itself
    keep = 3 if ".".join(labels[-2:]) in _TWO_LABEL_SUFFIXES else 2
    keep = min(keep, len(labels))
    return [".".join(labels[i:]) for i in range(len(labels) - keep + 1)]


def lookup_site[V](host: str | None, sites: Mapping[str, V]) -> tuple[str, V] | None:
    """The most specific ``[sites]`` entry that covers ``host``, as (key, value)."""
    table = {normalize(k): v for k, v in sites.items()}
    for key in site_keys(host):
        if key in table:
            return key, table[key]
    return None
