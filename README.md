<p align="center">
  <img src="banner.svg" alt="NIHIL — finite-domain constraint engine" width="100%">
</p>

# NIHIL

**A finite-domain constraint engine for problems defined by what must not be true.**

NIHIL combines domain propagation, global constraints, bounded search, and linear branch-and-bound optimization in a single dependency-free Python implementation.

## Solve a problem

```python
from nihil import World

world = World("triples").vars("xyz", range(1, 30))
world.require(("x", "y", "z"), lambda x, y, z: x*x + y*y == z*z)
world.forbid(("x", "y"), lambda x, y: x >= y)

world.first()  # {'x': 3, 'y': 4, 'z': 5}
world.count()  # number of surviving assignments
```

The model declares variables and constraints. Propagation removes unsupported values; search explores only the remaining assignments.

## Solver pipeline

<p align="center">
  <img src="architecture.svg" alt="NIHIL solver architecture" width="100%">
</p>

- **Extensional constraints:** generalized arc consistency (GAC) up to `ENUM_CAP` (20,000 tuples); larger scopes defer to search.
- **`all_different`:** singleton elimination, pigeonhole failure detection, and hidden singles.
- **`linear`:** bounds propagation for integer `Σ cᵢxᵢ ≤ / ≥ / == rhs` constraints.
- **Search:** minimum-remaining-values (MRV) and degree ordering, forward checking, and lazy enumeration.
- **Optimization:** branch-and-bound for linear objectives, Dantzig LP-relaxation bounds, and critical-variable branching.
- **Chronograph:** branch, merge (intersect), and diff constraint worlds.

## Forbid language

```text
world knapsack
var a b c d e in 0..1
require 12*a + 7*b + 11*c + 8*d + 9*e <= 26
maximize 24*a + 13*b + 23*c + 15*d + 16*e
```

```bash
python nihil.py run knapsack.nihil
```

The parser supports `world`, variable ranges, `all_different`, `require`, `forbid`, `maximize`, `minimize`, and `solve first|count|all`. Constraint expressions use an explicit AST allowlist: attribute access, indexing, comprehensions, assignment expressions, and arbitrary calls are rejected. Expressions are capped at 4,096 characters / 128 syntax nodes; `range()` is capped at `ENUM_CAP`. Integer-linear requirements are compiled into the linear global constraint.

## Run and verify

```bash
python nihil.py --test
python nihil.py
python nihil.py --bench
python nihil.py run knapsack.nihil
python fixpoint.py
```

The benchmark can be reproduced with `python nihil.py --bench`. The optimizer is checked against exact dynamic programming in the test suite.

## Theory and implementation boundary

The project draws an analogy to fixed-point consistency in theoretical closed-timelike-curve models: only self-consistent states survive. The PSPACE result associated with the Deutsch/Aaronson–Watrous model belongs to that theoretical model; it is not a claim about ordinary hardware or this Python implementation.

NIHIL runs on conventional hardware. NP-hard instances remain exponential in the worst case. Propagation and bounds can reduce the search space, but they do not remove the underlying complexity.

## Implemented surface

The public solver surface consists of bounded GAC, `all_different`, bounds-consistent linear constraints, linear branch-and-bound optimization, branch/merge/diff, and the Forbid language. These capabilities are exercised by the executable self-test suite and the optimizer's exact-reference tests.

Only execute `.nihil` files you trust.

## License

MIT. See [LICENSE](LICENSE).
