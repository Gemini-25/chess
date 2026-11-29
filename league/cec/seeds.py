"""Deterministic seeds and a small portable random number generator.

Every seed of the league is a function of (run seed, purpose name, index):
never of the execution order, the number of workers or the wall clock.
`random.Random` is avoided on purpose: only its `random()` stream is
guaranteed to stay the same across Python versions, while `choice` and
`shuffle` are not.
"""

import hashlib

MASK64 = (1 << 64) - 1
# Seeds are kept below 2**63 so that they fit a signed SQLite INTEGER.
SEED_MASK = (1 << 63) - 1


def derive_seed(run_seed, purpose, *index):
    """Seed for `purpose` and `index` under `run_seed` (0 <= seed < 2**63)."""
    text = "|".join([str(run_seed), str(purpose)] + [str(part) for part in index])
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & SEED_MASK


class DetRng:
    """SplitMix64: tiny, fast, identical on every platform and version."""

    def __init__(self, seed):
        self.state = int(seed) & MASK64

    def next_u64(self):
        self.state = (self.state + 0x9E3779B97F4A7C15) & MASK64
        z = self.state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
        return z ^ (z >> 31)

    def below(self, n):
        """Uniform integer in [0, n)."""
        if n <= 0:
            raise ValueError("below() needs a positive bound")
        # Rejection sampling keeps the distribution exactly uniform.
        limit = (1 << 64) - ((1 << 64) % n)
        while True:
            value = self.next_u64()
            if value < limit:
                return value % n

    def randint(self, low, high):
        """Uniform integer in [low, high]."""
        return low + self.below(high - low + 1)

    def choice(self, items):
        return items[self.below(len(items))]

    def chance(self, permille):
        """True with probability permille / 1000."""
        return self.below(1000) < permille

    def shuffle(self, items):
        """Fisher-Yates shuffle in place."""
        for i in range(len(items) - 1, 0, -1):
            j = self.below(i + 1)
            items[i], items[j] = items[j], items[i]
        return items

    def sample(self, items, count):
        """`count` distinct items in random order."""
        pool = list(items)
        self.shuffle(pool)
        return pool[:count]
