import re
from urllib.parse import unquote, urlsplit, urlunsplit

PUBLIC_PATHS = {
    "seloger": (
        {"seloger.com", "www.seloger.com"},
        r"/(?:annonces/achat/(?:[\w-]+/)*[\w-]+\.htm|annonce/achat/(?:[\w-]+/)+[\w-]+)/?",
    ),
    "pap": ({"pap.fr", "www.pap.fr"}, r"/annonces/[\w-]*-r\d+/?"),
    "bellesdemeures": (
        {"bellesdemeures.com", "www.bellesdemeures.com"},
        r"/annonces/vente/(?:[\w-]+/)*\d+/?",
    ),
    "leboncoin": (
        {"leboncoin.fr", "www.leboncoin.fr"},
        r"/(?:ad/ventes_immobilieres/\d+|ventes_immobilieres/\d+\.htm)/?",
    ),
}

PRIVATE_TEXT = re.compile(
    r"@|https?://|www\.|<[^>]*>|\b(?:bonjour|bonsoir|hello|dear|unsubscribe|désabonn|personnalis|votre\s+(?:sélection|alerte|recherche)|your\s+(?:selection|alert|search))"
    r"|(?:\+\d{1,3}[\s.-]?)?(?:\d[\s().-]?){9,}",
    re.IGNORECASE,
)


def public_property_text(value: str | None) -> str | None:
    if not value or PRIVATE_TEXT.search(value):
        return None
    return value


def public_listing_url(url: str | None, source: str) -> str | None:
    if not url or source not in PUBLIC_PATHS:
        return None
    try:
        parsed = urlsplit(url)
        if source == "seloger" and parsed.hostname in PUBLIC_PATHS["bellesdemeures"][0]:
            source = "bellesdemeures"
        hosts, path_pattern = PUBLIC_PATHS[source]
        if (
            parsed.scheme != "https"
            or parsed.hostname not in hosts
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
            or unquote(parsed.path) != parsed.path
            or not re.fullmatch(path_pattern, parsed.path)
        ):
            return None
        return urlunsplit(("https", parsed.hostname, parsed.path, "", ""))
    except ValueError:
        return None
