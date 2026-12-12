"""Exact hit-count distributions for summon history. No game calls or simulation."""
from functools import lru_cache
import math


def _binomial(n, chance, limit):
    """Return P(0 hits) through P(limit hits), omitting impossible counts."""
    if chance == 0 or chance == 1:
        hits = n if chance else 0
        return [float(k == hits) for k in range(min(n, limit) + 1)]
    return [math.exp(math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
                     + k * math.log(chance) + (n - k) * math.log1p(-chance))
            for k in range(min(limit, n) + 1)]


def _role_counts(n, chance, guarantee, carry, limit):
    """Successive role arrival times have a geometric law capped at guarantee."""
    miss = 1 - chance
    first = guarantee - carry
    yield miss ** n if n < first else 0.0
    arrivals = [0.0] * (n + 1)
    for t in range(1, min(first, n) + 1):
        arrivals[t] = miss ** (t - 1) * (1 if t == first else chance)
    expires = miss ** guarantee
    next_arrivals = [0.0] * (n + 1)
    for _ in range(min(limit, n)):
        # Occupancy after exactly k roles. At age guarantee, the remaining
        # probability goes to the next role instead of surviving another draw.
        occupancy = 0.0
        for t in range(1, n + 1):
            forced = expires * arrivals[t - guarantee] if t >= guarantee else 0.0
            following = chance * occupancy + forced
            occupancy = max(0.0, arrivals[t] + miss * occupancy - forced)
            # The old column is still needed for its delayed term.
            next_arrivals[t] = following
        yield occupancy
        arrivals, next_arrivals = next_arrivals, arrivals


@lru_cache(maxsize=128)
def pool_distribution(n, role, artifact, guarantee, carry, limit):
    if not guarantee or n < guarantee - carry:
        return tuple(_binomial(n, role + artifact, limit))
    result = [0.0] * (min(n, limit) + 1)
    for k, weight in enumerate(_role_counts(n, role, guarantee, carry, limit)):
        if not weight:
            continue
        # Conditional on the role positions, every remaining draw was an
        # ordinary non-role draw, including when the last role was guaranteed.
        bond_chance = artifact / (1 - role) if artifact else 0.0
        for bonds, prob in enumerate(_binomial(n - k, bond_chance, limit - k)):
            result[k + bonds] += weight * prob
    return tuple(result)


def combined_percentile(samples, hits):
    combined = [1.0]
    for sample in samples:
        distribution = pool_distribution(*sample, hits)
        merged = [0.0] * min(hits + 1, len(combined) + len(distribution) - 1)
        for k, weight in enumerate(combined):
            for j in range(min(len(distribution), len(merged) - k)):
                merged[k + j] += weight * distribution[j]
        combined = merged
    score = math.fsum(combined[:hits]) + 0.5 * combined[hits]
    return min(100.0, 100 * score)
