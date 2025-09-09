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

# FYI: secrets.token_hex(32)
MEDIA_SALT = {
    Chain.k_ruoka: bytearray.fromhex(os.environ["MEDIA_SALT_K_RUOKA"]),
    Chain.lidl: bytearray.fromhex(os.environ["MEDIA_SALT_LIDL"]),
    Chain.tokmanni: bytearray.fromhex(os.environ["MEDIA_SALT_TOKMANNI"]),
}

# FYI: lower index has prio
SOURCE_PRIORITY = (
    Chain.k_ruoka,
    Chain.tokmanni,
    Chain.lidl,
)
