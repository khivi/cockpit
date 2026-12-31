from __future__ import annotations

import hashlib

ADJECTIVES = tuple(
    "cosmic lunar solar nebula quantum amber crimson azure verdant golden silver obsidian "
    "electric frosted gilded hidden swift silent ember twilight radiant stormy molten polar "
    "feral noble rugged velvet crystal shadow".split()
)
NOUNS = tuple(
    "otter falcon badger lynx heron marten ibex raven viper kestrel panther wombat tapir "
    "narwhal gecko mantis comet pulsar quasar meteor cypress juniper bramble thistle boulder "
    "canyon glacier harbor lantern compass".split()
)


def codename(seed: str) -> str:
    n = int.from_bytes(
        hashlib.blake2b(seed.encode("utf-8"), digest_size=8).digest(), "big"
    )
    return f"{ADJECTIVES[(n >> 16) % len(ADJECTIVES)]}-{NOUNS[n % len(NOUNS)]}"
