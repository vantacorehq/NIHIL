# NIHIL

<p align="center">
  <img src="docs/architecture.svg" alt="Declarative constraint execution" width="100%">
</p>

A finite-domain constraint solver with propagation, bounded search, and linear optimization.

NIHIL models problems as finite variable domains plus constraints. Propagation removes values that cannot participate in a solution; search explores the remaining assignments. The implementation is dependency-free Python.

## Core capabilities

- Extensional constraints with generalized arc consistency (GAC) up to `ENUM_CAP` (20,000 tuples); larger scopes are deferred to search.
- `all_different` propagation with singleton elimination, pigeonhole failure detection, and hidden singles.
- Bounds propagation for integer linear constraints.
- MRV and degree-based variable ordering, forward checking, and lazy solution enumeration.
- Branch-and-bound optimization for linear objectives, with LP-relaxation bounds and critical-variable branching.
- World branching, merging by intersection, and constraint diffs.
- A small declarative language, Forbid, with an AST allowlist rather than unrestricted Python evaluation.

See the [solver architecture diagram](architecture.svg) for the propagation and search pipeline.

## Python API

```python
from nihil import World

world = World("triples").vars("xyz", range(1, 30))
world.require(("x", "y", "z"), lambda x, y, z: x * x + y * y == z * z)
world.forbid(("x", "y"), lambda x, y: x >= y)

solution = world.first()
count = world.count()
```

The example defines a Pythagorean triple with `x < y`. `first()` returns one surviving assignment; `count()` counts the solutions.

## Forbid language

Create `knapsack.nihil`:

```text
world knapsack
var a b c d e in 0..1
require 12*a + 7*b + 11*c + 8*d + 9*e <= 26
maximize 24*a + 13*b + 23*c + 15*d + 16*e
```

Run it:

```bash
python nihil.py run knapsack.nihil
```

The language supports `world`, variable ranges, `all_different`, `require`, `forbid`, `maximize`, `minimize`, and `solve first|count|all`. Expressions are limited to an explicit AST allowlist, 4,096 characters, and 128 syntax nodes. `range()` is capped by `ENUM_CAP`.

Only execute `.nihil` files you trust.

## Run and test

```bash
python nihil.py --test
python nihil.py
python nihil.py --bench
python nihil.py run knapsack.nihil
python fixpoint.py
```

The optimizer is checked against exact dynamic programming in the test suite.

## Complexity and interpretation

The project uses a fixed-point consistency analogy inspired by theoretical constraint models. This is an analogy about the solver's modeling approach, not a claim that the implementation changes the computational complexity of ordinary hardware.

NIHIL runs on conventional hardware. NP-hard instances remain exponential in the worst case. Propagation and bounds can reduce search, but do not remove worst-case complexity.

## Implemented surface

The public solver surface comprises bounded GAC, `all_different`, bounds-consistent linear constraints, linear branch-and-bound optimization, branch/merge/diff, and the Forbid language. These capabilities are exercised by the executable self-test suite and exact-reference optimizer tests.

## License

MIT. See [LICENSE](LICENSE).
