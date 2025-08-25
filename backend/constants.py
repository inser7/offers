import os
from enum import StrEnum, auto


class Brand(StrEnum):
    # k-ruoka
    k_citymarket = "k-citymarket"
    k_supermarket = "k-supermarket"
    k_market = "k-market"
    neste_k = "neste-k"
    # lidl
    lidl = auto()
    # tokmanni
    tokmanni = auto()


class Chain(StrEnum):
    k_ruoka = "k-ruoka"
    lidl = auto()
    tokmanni = auto()


class Unit(StrEnum):
    g = auto()
    kg = auto()
    l = auto()  # NOQA: E741
    ml = auto()
    pc = auto()


CITIES = [
    "Helsinki",
    "Espoo",
    "Vantaa",
]

ENVIRONMENT = os.getenv("ENVIRONMENT")

ENVIRONMENT_REMOTE = ENVIRONMENT in set(("development", "production"))

# FYI: secrets.token_bytes(32).hex()
MEDIA_SALT = {
    Chain.k_ruoka: bytearray.fromhex(""),
    Chain.lidl: bytearray.fromhex(""),
}

MEDIA_URL_TO_CHAIN = {
    "https://public.keskofiles.com/f/k-ruoka/": Chain.k_ruoka,
    "https://imgproxy-retcat.assets.schwarz/": Chain.lidl,
}

PRODUCT_ID_EXTERNAL_SALT = {
    Chain.k_ruoka: bytearray.fromhex(""),
    Chain.lidl: bytearray.fromhex(""),
}

# FYI: lower index has prio
SOURCE_PRIORITY = (
    Chain.k_ruoka,
    Chain.tokmanni,
    Chain.lidl,
)
