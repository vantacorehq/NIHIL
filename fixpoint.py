"""NIHIL — classical EMULATION of the Fixation Core.
Real closed timelike curves (CTCs) don't exist in our lab, so we find
fixed points the honest way: by brute force and iteration.
Run:  python fixpoint.py
"""

def fixed_points(f, universe):
    """All x with f(x) == x: the 'paradox-free worlds'."""
    return [x for x in universe if f(x) == x]

def deutsch_fixed_distribution(M, iters=5000):
    """Solve p = M·p by damped iteration for a column-stochastic matrix."""
    import math

    M = [list(map(float, row)) for row in M]
    n = len(M)
    if n == 0 or any(len(row) != n for row in M):
        raise ValueError("M must be a non-empty square matrix")
    if any(not math.isfinite(value) or value < 0 for row in M for value in row):
        raise ValueError("M must contain finite non-negative probabilities")
    if any(abs(sum(M[i][j] for i in range(n)) - 1.0) > 1e-9 for j in range(n)):
        raise ValueError("columns of M must sum to 1")
    if not isinstance(iters, int) or isinstance(iters, bool) or iters <= 0:
        raise ValueError("iters must be a positive integer")
    p = [1.0 / n] * n
    for _ in range(iters):
        q = [sum(M[i][j] * p[j] for j in range(n)) for i in range(n)]
        p = [0.5 * a + 0.5 * b for a, b in zip(p, q)]
        total = sum(p)
        p = [value / total for value in p]
    return p

if __name__ == "__main__":
    print("⟁ NIHIL :: Fixation Core (emulation)\n")
    print("NOT-world (grandfather paradox: x -> not x):")
    print("  deterministic fixed points:", fixed_points(lambda x: not x, [False, True]))
    p = deutsch_fixed_distribution([[0, 1], [1, 0]])
    print("  Deutsch-consistent state: P(0)=%.3f  P(1)=%.3f" % tuple(p))
    print("  -> the paradox is resolved by a probabilistic mixture, not a crash.\n")
    print("Identity world (x -> x): every point is allowed:", fixed_points(lambda x: x, range(4)))
