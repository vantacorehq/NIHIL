#!/usr/bin/env python3
"""
⟁ NIHIL  v0.2
════════════════════════════════════════════════════════════════════════
You do not write an algorithm. You FORBID worlds. What survives is the answer.

A real constraint engine in one file, zero dependencies:

  • generalized arc consistency (GAC) on bounded extensional constraints (up to ENUM_CAP tuples)
  • global constraints: all_different (pigeonhole + hidden singles),
    linear sums (<=, >=, ==) with bounds propagation
  • MRV + degree search with forward checking
  • branch & bound OPTIMISATION of linear objectives (maximize / minimize)
  • lazy carving of ALL worlds: first / count / exists / best / carve
  • Chronograph: branch(), merge() (intersect realities), diff()
  • the "Forbid" language: write problems in .nihil text files and run them

Classical shadow of the Fixation Core: same idea, ordinary silicon.
NP-hard problems stay exponential in the worst case; propagation prunes
most of the space before it is ever explored.

Usage:
  python nihil.py                  demos
  python nihil.py --test           self-tests
  python nihil.py --bench          timings
  python nihil.py run FILE.nihil  run a problem written in the Forbid language
"""
from __future__ import annotations

import ast
import math
import sys
import time
from collections import deque
from itertools import product
from fractions import Fraction

__version__ = "0.2.0"
__all__ = ["World", "load"]

ENUM_CAP = 20000  # max tuples enumerated per constraint revision
MAX_DOMAIN_VALUES = 20000  # bound materialized variable domains
MAX_SOURCE_BYTES = 1024 * 1024


def _finite_number(value):
    return type(value) is int or (isinstance(value, float) and math.isfinite(value))


# ─────────────────────────── constraints ────────────────────────────
class _Forbid:
    """pred(*values) is True  ⇒  that combination is FORBIDDEN."""
    __slots__ = ("scope", "pred", "label")

    def __init__(self, scope, pred, label):
        self.scope, self.pred, self.label = tuple(scope), pred, label

    def propagate(self, dom):
        scope = self.scope
        free = [v for v in scope if len(dom[v]) > 1]
        if not free:
            vals = [next(iter(dom[v])) for v in scope]
            return None if self.pred(*vals) else set()
        if len(free) == 1:  # forward checking
            f = free[0]
            idx = scope.index(f)
            base = [next(iter(dom[v])) if len(dom[v]) == 1 else None for v in scope]
            keep = []
            for x in dom[f]:
                base[idx] = x
                if not self.pred(*base):
                    keep.append(x)
            if not keep:
                return None
            if len(keep) < len(dom[f]):
                dom[f] = frozenset(keep)
                return {f}
            return set()
        size = 1
        for v in scope:
            size *= len(dom[v])
            if size > ENUM_CAP:
                return set()
        supported = {v: set() for v in scope}
        for combo in product(*(dom[v] for v in scope)):
            if not self.pred(*combo):
                for v, x in zip(scope, combo):
                    supported[v].add(x)
        changed = set()
        for v in scope:
            if len(supported[v]) < len(dom[v]):
                dom[v] = dom[v] & frozenset(supported[v])
                if not dom[v]:
                    return None
                changed.add(v)
        return changed


class _AllDifferent:
    __slots__ = ("scope", "label")

    def __init__(self, scope, label):
        self.scope, self.label = tuple(scope), label

    def propagate(self, dom):
        scope = self.scope
        changed = set()
        queue = [v for v in scope if len(dom[v]) == 1]
        done = set()
        while queue:
            v = queue.pop()
            if v in done:
                continue
            done.add(v)
            x = next(iter(dom[v]))
            for u in scope:
                if u != v and x in dom[u]:
                    if len(dom[u]) == 1:
                        return None
                    dom[u] = dom[u] - {x}
                    changed.add(u)
                    if len(dom[u]) == 1:
                        queue.append(u)
        union = set()
        for v in scope:
            union |= dom[v]
        if len(union) < len(scope):
            return None
        if len(union) == len(scope):
            for x in union:
                holders = [v for v in scope if x in dom[v]]
                if len(holders) == 1 and len(dom[holders[0]]) > 1:
                    dom[holders[0]] = frozenset([x])
                    changed.add(holders[0])
        return changed


class _Linear:
    """sum(coef_i * x_i)  op  rhs   with op in '<=', '>=', '=='  (bounds consistency)."""
    __slots__ = ("scope", "coef", "op", "rhs", "label")

    def __init__(self, scope, coef, op, rhs, label):
        self.scope, self.coef, self.op, self.rhs, self.label = tuple(scope), tuple(coef), op, rhs, label

    def propagate(self, dom):
        scope, coef, op, rhs = self.scope, self.coef, self.op, self.rhs
        lo, hi = [], []
        for v, c in zip(scope, coef):
            a, b = min(dom[v]), max(dom[v])
            lo.append(c * a if c >= 0 else c * b)
            hi.append(c * b if c >= 0 else c * a)
        slo, shi = sum(lo), sum(hi)
        if op in ("<=", "==") and slo > rhs:
            return None
        if op in (">=", "==") and shi < rhs:
            return None
        changed = set()
        for i, (v, c) in enumerate(zip(scope, coef)):
            keep = dom[v]
            if op in ("<=", "=="):
                rest = slo - lo[i]
                keep = frozenset(x for x in keep if c * x + rest <= rhs)
            if op in (">=", "=="):
                rest = shi - hi[i]
                keep = frozenset(x for x in keep if c * x + rest >= rhs)
            if not keep:
                return None
            if len(keep) < len(dom[v]):
                dom[v] = keep
                changed.add(v)
        return changed


# ───────────────────────────── the world ────────────────────────────
class World:
    """A space of possible worlds. Declare variables, forbid what cannot be, carve."""

    def __init__(self, name: str = "world"):
        self.name = name
        self._dom: dict = {}
        self._cons: list = []
        self.stats = {"nodes": 0, "fails": 0, "seconds": 0.0}

    # ---- declaring the space -------------------------------------------------
    def var(self, name, domain):
        try:
            hash(name)
        except TypeError as error:
            raise TypeError("variable names must be hashable") from error
        if name in self._dom:
            raise ValueError(f"variable {name!r} is already declared")
        values = []
        for value in domain:
            if len(values) >= MAX_DOMAIN_VALUES:
                raise ValueError(
                    f"domain for {name!r} exceeds MAX_DOMAIN_VALUES ({MAX_DOMAIN_VALUES})"
                )
            values.append(value)
        materialized = frozenset(values)
        self._dom[name] = materialized
        return self

    def vars(self, names, domain):
        # Materialize the shared domain once: callers may pass a one-shot
        # iterator, which must produce the same values for every variable.
        names = tuple(names)
        values = []
        for value in domain:
            if len(values) >= MAX_DOMAIN_VALUES:
                raise ValueError(
                    f"domain exceeds MAX_DOMAIN_VALUES ({MAX_DOMAIN_VALUES})"
                )
            values.append(value)
        values = tuple(values)
        # Validate and materialize everything before changing the world.
        if len(set(names)) != len(names):
            raise ValueError("variable names in vars() must be unique")
        try:
            materialized = frozenset(values)
        except TypeError as error:
            raise TypeError("domain values must be hashable") from error
        self._dom.update((name, materialized) for name in names)
        return self

    def _scope(self, scope):
        scope = (scope,) if isinstance(scope, str) else tuple(scope)
        for v in scope:
            if v not in self._dom:
                raise KeyError(f"undeclared variable {v!r}")
        if len(set(scope)) != len(scope):
            raise ValueError("repeated variable in scope")
        return scope

    # ---- the Chisel: forbidding ---------------------------------------------
    def forbid(self, scope, pred, label=None):
        """Worlds where pred(*values_of_scope) is True do not exist."""
        if not callable(pred):
            raise TypeError("pred must be callable")
        self._cons.append(_Forbid(self._scope(scope), pred, label))
        return self

    def require(self, scope, pred, label=None):
        """Sugar: forbid everything where pred is False."""
        if not callable(pred):
            raise TypeError("pred must be callable")
        return self.forbid(scope, lambda *a: not pred(*a), label)

    def all_different(self, names, label=None):
        self._cons.append(_AllDifferent(self._scope(names), label))
        return self

    def linear(self, terms: dict, op: str, rhs, label=None):
        """Global linear constraint: sum(coef*var) op rhs, op in <=, >=, ==."""
        if op not in ("<=", ">=", "=="):
            raise ValueError("op must be '<=', '>=' or '=='")
        if not isinstance(terms, dict) or any(not _finite_number(c) for c in terms.values()):
            raise ValueError("linear coefficients must be finite real numbers")
        if not _finite_number(rhs):
            raise ValueError("linear rhs must be a finite real number")
        scope = self._scope(list(terms))
        for variable in scope:
            if any(not _finite_number(value) for value in self._dom[variable]):
                raise ValueError(f"linear variable {variable!r} must have a finite numeric domain")
        self._cons.append(_Linear(scope, [terms[v] for v in scope], op, rhs, label))
        return self

    def forbid_values(self, name, values):
        if name not in self._dom:
            raise KeyError(f"undeclared variable {name!r}")
        excluded = frozenset(values)
        self._dom[name] = self._dom[name] - excluded
        return self

    # ---- propagation ----------------------------------------------------------
    def _index(self):
        by_var = {v: [] for v in self._dom}
        for c in self._cons:
            for v in c.scope:
                by_var[v].append(c)
        return by_var

    def _propagate(self, dom, by_var, touched=None):
        if any(not d for d in dom.values()):
            return False
        queue = deque(self._cons) if touched is None else deque(c for v in touched for c in by_var[v])
        inq = set(map(id, queue))
        while queue:
            c = queue.popleft()
            inq.discard(id(c))
            res = c.propagate(dom)
            if res is None:
                return False
            for v in res:
                for d in by_var[v]:
                    if id(d) not in inq:
                        queue.append(d)
                        inq.add(id(d))
        return True

    # ---- search ----------------------------------------------------------------
    @staticmethod
    def _ordered(values):
        try:
            return sorted(values)
        except TypeError:
            return sorted(
                values,
                key=lambda value: (
                    type(value).__module__,
                    type(value).__qualname__,
                    repr(value),
                ),
            )

    def _search(self, dom, by_var):
        # An explicit stack avoids Python recursion limits and keeps search
        # independent of the process-global recursion limit.
        stack = [dom]
        while stack:
            current = stack.pop()
            pending = [v for v in current if len(current[v]) > 1]
            if not pending:
                yield {v: next(iter(d)) for v, d in current.items()}
                continue
            v = min(pending, key=lambda u: (len(current[u]), -len(by_var[u])))
            # Reverse push order so the smallest value is explored first.
            for x in reversed(self._ordered(current[v])):
                child = dict(current)
                child[v] = frozenset([x])
                self.stats["nodes"] += 1
                if self._propagate(child, by_var, [v]):
                    stack.append(child)
                else:
                    self.stats["fails"] += 1

    # ---- observing worlds -------------------------------------------------------
    def carve(self, limit=None):
        """Lazily yield every surviving world (dict var → value).

        limit is the maximum number of worlds to yield. Zero yields none;
        negative values and non-integers are rejected.
        """
        if limit is not None and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit < 0
        ):
            raise ValueError("limit must be a non-negative integer or None")
        self.stats = {"nodes": 0, "fails": 0, "seconds": 0.0}
        if limit == 0:
            return
        t0 = time.perf_counter()
        try:
            by_var = self._index()
            dom = dict(self._dom)
            if not self._propagate(dom, by_var):
                return
            n = 0
            for sol in self._search(dom, by_var):
                yield sol
                n += 1
                if limit is not None and n >= limit:
                    return
        finally:
            self.stats["seconds"] = time.perf_counter() - t0

    def first(self):
        return next(self.carve(1), None)

    def exists(self):
        return self.first() is not None

    def count(self, limit=None):
        return sum(1 for _ in self.carve(limit))

    def best(self, score, maximize=True, limit=None):
        """Exhaustively pick the best world by an arbitrary score(world)."""
        if not callable(score):
            raise TypeError("score must be callable")
        if not isinstance(maximize, bool):
            raise TypeError("maximize must be a bool")
        pick, top = None, None
        for w in self.carve(limit):
            s = score(w)
            if pick is None or (s > top if maximize else s < top):
                pick, top = w, s
        return pick, top

    def optimize(self, objective: dict, maximize=True):
        """Branch & bound on a LINEAR objective {var: coef}. Returns (world, value).

        Bounds come from the LP relaxation of every linear constraint (Dantzig
        fractional bound); branching splits on the critical (fractional) variable.
        """
        if not isinstance(objective, dict):
            raise TypeError("objective must be a dict mapping variables to coefficients")
        if not isinstance(maximize, bool):
            raise TypeError("maximize must be a bool")
        self.stats = {"nodes": 0, "fails": 0, "seconds": 0.0}
        t0 = time.perf_counter()
        offset = objective.get(None, 0)
        if not _finite_number(offset):
            raise ValueError("objective constant must be a finite real number")
        for v in objective:
            if v is not None and v not in self._dom:
                raise KeyError(f"undeclared variable {v!r}")
        for variable, coefficient in objective.items():
            if not _finite_number(coefficient):
                raise ValueError("objective coefficients must be finite real numbers")
            if variable is not None and any(
                not _finite_number(value) for value in self._dom[variable]
            ):
                raise ValueError(f"objective variable {variable!r} must have a finite numeric domain")
        sign = 1 if maximize else -1
        # None carries the constant term parsed from a Forbid-language objective.
        obj = {v: sign * c for v, c in objective.items() if v is not None}  # always maximise internally
        by_var = self._index()
        lin = []
        for con in self._cons:
            if isinstance(con, _Linear):
                if con.op in ("<=", "=="):
                    lin.append((con.scope, con.coef, con.rhs))
                if con.op in (">=", "=="):
                    lin.append((con.scope, tuple(-a for a in con.coef), -con.rhs))
        # Integer bounds are kept exact. Floating-point bounds are used only
        # to choose branches; they never prune a subtree.
        integral = (
            all(type(c) is int for c in obj.values())
            and all(type(x) is int for v in obj for x in self._dom[v])
            and all(type(a) is int for _, coef, rhs in lin for a in coef)
            and all(type(rhs) is int for _, _, rhs in lin)
        )
        dom = dict(self._dom)
        best = [None, None]
        NEG = float("-inf")

        def bound_info(d):
            base = sum(max(c * min(d[v]), c * max(d[v])) for v, c in obj.items())
            top, crit = base, None
            for scope, coef, B in lin:
                cap, val, items = B, 0, []
                inscope = set(scope)
                for v, c in obj.items():
                    if v not in inscope:
                        val += max(c * min(d[v]), c * max(d[v]))
                for v, a in zip(scope, coef):
                    c = obj.get(v, 0)
                    lo, hi = min(d[v]), max(d[v])
                    if a > 0 and c > 0:
                        cap -= a * lo; val += c * lo
                        if hi > lo:
                            ratio = Fraction(c, a) if integral else c / a
                            items.append((ratio, a, c, hi - lo, v))
                    elif a > 0:
                        cap -= a * lo; val += c * lo
                    else:
                        cap -= a * hi; val += max(c * lo, c * hi)
                if cap < 0:
                    return NEG, None
                items.sort(key=lambda item: (item[0], item[1], item[2], item[3], repr(item[4])), reverse=True)
                cvar = None
                for _, a, c, span, v in items:
                    if a * span <= cap:
                        cap -= a * span; val += c * span
                    else:
                        val += Fraction(c * cap, a) if integral else c * cap / a
                        cvar = v
                        break
                if val < top:
                    top, crit = val, cvar
            return top, crit

        def cannot_beat(b):
            if best[1] is None:
                return False
            if b == NEG:
                return True
            if not integral:
                return False
            return b <= best[1]

        try:
            if self._propagate(dom, by_var):
                stack = [dom]
                while stack:
                    current = stack.pop()
                    b, crit = bound_info(current)
                    if cannot_beat(b):
                        continue
                    pending = [v for v in current if len(current[v]) > 1]
                    if not pending:
                        world = {v: next(iter(values)) for v, values in current.items()}
                        value = sum(c * world[v] for v, c in obj.items())
                        if best[1] is None or value > best[1]:
                            best[0], best[1] = world, value
                        continue
                    if crit is not None and len(current[crit]) > 1:
                        variable = crit
                    else:
                        variable = min(
                            pending, key=lambda u: (len(current[u]), -len(by_var[u]))
                        )
                    coefficient = obj.get(variable, 0)
                    ordered = sorted(
                        current[variable], key=lambda value: -coefficient * value
                    )
                    for value in reversed(ordered):
                        child = dict(current)
                        child[variable] = frozenset([value])
                        self.stats["nodes"] += 1
                        if self._propagate(child, by_var, [variable]):
                            stack.append(child)
                        else:
                            self.stats["fails"] += 1
        finally:
            self.stats["seconds"] = time.perf_counter() - t0
        if best[0] is None:
            return None, None
        return best[0], sign * best[1] + offset

    # ---- Chronograph: git for possibilities ------------------------------------
    def branch(self, name=None):
        b = World(name or self.name + "'")
        b._dom, b._cons = dict(self._dom), list(self._cons)
        return b

    def merge(self, other, name=None):
        """Intersection of two realities: variables meet, constraints add up."""
        if not isinstance(other, World):
            raise TypeError("other must be a World")
        m = World(name or f"{self.name}∩{other.name}")
        # Preserve declaration order instead of iterating a set: variable
        # order breaks ties in MRV search and therefore affects first().
        for v in dict.fromkeys((*self._dom, *other._dom)):
            a, b = self._dom.get(v), other._dom.get(v)
            m._dom[v] = a & b if a is not None and b is not None else (a if a is not None else b)
        m._cons = self._cons + other._cons
        return m

    def diff(self, other, limit=100000):
        """How two realities differ: worlds only in self, only in other, in both."""
        if not isinstance(other, World):
            raise TypeError("other must be a World")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        key = lambda w: frozenset(w.items())
        A = {key(w): w for w in self.carve(limit)}
        B = {key(w): w for w in other.carve(limit)}
        return {
            "only_self": [A[k] for k in A.keys() - B.keys()],
            "only_other": [B[k] for k in B.keys() - A.keys()],
            "both": [A[k] for k in A.keys() & B.keys()],
        }

    def __repr__(self):
        return f"<World {self.name}: {len(self._dom)} vars, {len(self._cons)} bans>"


# ═════════════════════ the "Forbid" language .nihil ═════════════════════
def _safe_range(*args):
    values = range(*args)
    try:
        size = len(values)
    except OverflowError as error:
        raise ValueError("range in a constraint exceeds the enumeration cap") from error
    if size > ENUM_CAP:
        raise ValueError(f"range in a constraint exceeds ENUM_CAP ({ENUM_CAP})")
    return values


_SAFE_CALLS = {"abs": abs, "min": min, "max": max, "sum": sum, "len": len, "range": _safe_range}
_EXPR_NODES = {
    ast.Expression, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare,
    ast.Name, ast.Constant, ast.Call, ast.Load, ast.And, ast.Or, ast.Not,
    ast.UAdd, ast.USub, ast.Invert, ast.Add, ast.Sub, ast.Mult, ast.Div,
    ast.FloorDiv, ast.Mod, ast.Pow, ast.BitAnd, ast.BitOr, ast.BitXor,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Is, ast.IsNot, ast.List, ast.Tuple, ast.Set,
}


def _compile(expr: str, declared):
    expr = expr.strip()
    if len(expr) > 4096:
        raise ValueError("constraint expression exceeds 4096 characters")
    tree = ast.parse(expr, mode="eval")
    nodes = list(ast.walk(tree))
    if len(nodes) > 128:
        raise ValueError("constraint expression exceeds 128 syntax nodes")
    scope = []
    for n in nodes:
        if type(n) not in _EXPR_NODES:
            raise ValueError(f"construct not allowed in expression: {expr!r}")
        if isinstance(n, ast.Call):
            if not isinstance(n.func, ast.Name) or n.func.id not in _SAFE_CALLS or n.keywords:
                raise ValueError(f"call not allowed in expression: {expr!r}")
        if isinstance(n, ast.Constant):
            value = n.value
            if not (value is None or type(value) in (bool, int, float, str)):
                raise ValueError(f"constant type not allowed in expression: {expr!r}")
            if type(value) is int and value.bit_length() > 256:
                raise ValueError("integer literal exceeds 256 bits")
            if type(value) is float and not math.isfinite(value):
                raise ValueError("floating-point literals must be finite")
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Pow):
            if not isinstance(n.right, ast.Constant) or type(n.right.value) is not int or abs(n.right.value) > 16:
                raise ValueError("exponent must be an integer literal between -16 and 16")
        if isinstance(n, ast.Name) and n.id in declared and n.id not in scope:
            scope.append(n.id)
        elif isinstance(n, ast.Name) and n.id not in declared and n.id not in _SAFE_CALLS:
            raise ValueError(f"unknown name {n.id!r} in {expr!r}")
    code = compile(tree, "<nihil>", "eval")
    env = {"__builtins__": {}, **_SAFE_CALLS}
    return tuple(scope), (lambda *vals: eval(code, env, dict(zip(scope, vals))))


def _linear(node):
    """AST → {var: coef, None: const}  (linear expressions only)."""
    def merge(a, b, s=1):
        out = dict(a)
        for k, v in b.items():
            out[k] = out.get(k, 0) + s * v
        return out
    if isinstance(node, ast.Expression):
        return _linear(node.body)
    if isinstance(node, ast.Name):
        return {node.id: 1}
    if isinstance(node, ast.Constant):
        return {None: node.value}
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return {k: -v for k, v in _linear(node.operand).items()}
    if isinstance(node, ast.BinOp):
        l, r = _linear(node.left), _linear(node.right)
        if isinstance(node.op, ast.Add):
            return merge(l, r)
        if isinstance(node.op, ast.Sub):
            return merge(l, r, -1)
        if isinstance(node.op, ast.Mult):
            for a, b in ((l, r), (r, l)):
                if set(a) == {None}:
                    return {k: a[None] * v for k, v in b.items()}
    raise ValueError("objective must be linear, e.g. 3*x + 2*y")


def _try_linear(w, expr):
    """If expr is `linear <op> linear` over integers, register a fast global constraint."""
    try:
        node = ast.parse(expr.strip(), mode="eval").body
        if not (isinstance(node, ast.Compare) and len(node.ops) == 1):
            return False
        op = {ast.LtE: "<=", ast.GtE: ">=", ast.Eq: "==", ast.Lt: "<", ast.Gt: ">"}.get(type(node.ops[0]))
        if op is None:
            return False
        l, r = _linear(node.left), _linear(node.comparators[0])
        terms = {}
        for k, v in l.items():
            terms[k] = terms.get(k, 0) + v
        for k, v in r.items():
            terms[k] = terms.get(k, 0) - v
        const = terms.pop(None, 0)
        if not all(isinstance(x, int) for x in list(terms.values()) + [const]):
            return False
        if any(v not in w._dom for v in terms):
            return False
        terms = {k: v for k, v in terms.items() if v != 0}
        if not terms:
            return False
        rhs = -const
        if op == "<":
            op, rhs = "<=", rhs - 1
        elif op == ">":
            op, rhs = ">=", rhs + 1
        w.linear(terms, op, rhs, expr.strip())
        return True
    except (ValueError, TypeError):
        return False


def _strip_comment(line: str) -> str:
    """Remove a Forbid-language comment without truncating quoted strings."""
    quote = None
    escaped = False
    for i, char in enumerate(line):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in ("'", '"'):
            quote = char
        elif char == "#":
            return line[:i]
    return line


def load(text: str):
    """Parse Forbid-language text → (World, goal, objective|None).

        world knapsack
        var a b c in 0..1
        require 3*a + 4*b + 5*c <= 7
        maximize 4*a + 5*b + 6*c
        solve first            # first | count | all
    """
    if not isinstance(text, str):
        raise TypeError("Forbid source must be a string")
    try:
        source_size = len(text.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise ValueError("Forbid source must be valid UTF-8 text") from error
    if source_size > MAX_SOURCE_BYTES:
        raise ValueError(f"Forbid source exceeds the {MAX_SOURCE_BYTES}-byte limit")
    import keyword
    w, goal, objective = World("world"), "first", None
    world_seen = False
    for raw in text.splitlines():
        line = _strip_comment(raw).strip()
        if not line:
            continue
        parts = line.split(None, 1)
        kw, rest = parts[0], parts[1] if len(parts) == 2 else ""
        if kw == "world":
            if world_seen or not rest.strip():
                raise ValueError("world syntax is: world NAME (once per file)")
            w.name = rest.strip()
            world_seen = True
        elif kw == "var":
            tokens = rest.split()
            if "in" not in tokens:
                raise ValueError("var syntax is: var NAME [NAME ...] in LOW..HIGH")
            in_index = tokens.index("in")
            identifiers = tokens[:in_index]
            if not identifiers or in_index != len(tokens) - 2:
                raise ValueError("var syntax is: var NAME [NAME ...] in LOW..HIGH")
            dom = tokens[-1]
            if any(not name.isidentifier() or keyword.iskeyword(name)
                   or name in _SAFE_CALLS for name in identifiers):
                raise ValueError("variable names must be valid, non-keyword identifiers")
            if len(set(identifiers)) != len(identifiers):
                raise ValueError("variable names in a declaration must be unique")
            if any(name in w._dom for name in identifiers):
                raise ValueError("a variable may only be declared once")
            bounds = dom.strip().split("..")
            if len(bounds) != 2:
                raise ValueError("variable domain must use LOW..HIGH")
            lo, hi = map(int, bounds)
            if hi < lo:
                raise ValueError("variable domain upper bound must be >= lower bound")
            size = hi - lo + 1
            if size > MAX_DOMAIN_VALUES:
                raise ValueError(
                    f"variable domain exceeds MAX_DOMAIN_VALUES ({MAX_DOMAIN_VALUES})"
                )
            w.vars(identifiers, range(lo, hi + 1))
        elif kw == "all_different":
            names = rest.split()
            if not names:
                raise ValueError("all_different requires at least one variable")
            w.all_different(names)
        elif kw in ("forbid", "require"):
            if not rest.strip():
                raise ValueError(f"{kw} requires an expression")
            if kw == "require" and _try_linear(w, rest):
                continue
            scope, fn = _compile(rest, w._dom)
            (w.forbid if kw == "forbid" else w.require)(scope, fn, rest.strip())
        elif kw in ("maximize", "minimize"):
            # Keep the constant term so reported optimum values match the
            # expression written by the user, not only its variable terms.
            if not rest.strip():
                raise ValueError(f"{kw} requires a linear objective")
            terms = _linear(ast.parse(rest.strip(), mode="eval"))
            if any(variable is not None and variable not in w._dom for variable in terms):
                raise ValueError("objective references an undeclared variable")
            if any(not _finite_number(value) for value in terms.values()):
                raise ValueError("objective coefficients must be finite real numbers")
            objective = (terms, kw == "maximize")
        elif kw == "solve":
            goal = rest.strip() or "first"
        else:
            raise ValueError(f"unknown statement: {line!r}")
    if goal not in {"first", "count", "all"}:
        raise ValueError("solve goal must be 'first', 'count' or 'all'")
    return w, goal, objective


def run_text(text: str, out=print):
    w, goal, objective = load(text)
    out(f"⟁ {w.name}: {len(w._dom)} variables, {len(w._cons)} bans")
    if objective:
        sol, val = w.optimize(*objective)
        out(f"  optimum = {val}\n  {sol}" if sol is not None else "  no world survives (∅)")
    elif goal == "count":
        out(f"  surviving worlds: {w.count()}")
    elif goal == "all":
        n = 0
        for s in w.carve():
            n += 1
            if n <= 20:
                out(f"  {s}")
        out(f"  total: {n}")
    else:
        s = w.first()
        out(f"  {s}" if s is not None else "  no world survives (∅)")
    out(f"  [nodes={w.stats['nodes']} fails={w.stats['fails']} time={w.stats['seconds']*1000:.1f} ms]")


# ═══════════════════════════ problems / demos ═══════════════════════════
def queens(n):
    w = World(f"{n}-queens")
    cols = [f"q{i}" for i in range(n)]
    w.vars(cols, range(n)).all_different(cols)
    for i in range(n):
        for j in range(i + 1, n):
            w.forbid((cols[i], cols[j]), lambda a, b, d=j - i: abs(a - b) == d)
    return w


def sudoku(grid: str):
    """Build a 9×9 Sudoku model from exactly 81 digits or blank markers."""
    if not isinstance(grid, str) or len(grid) != 81 or any(ch not in "0123456789." for ch in grid):
        raise ValueError("Sudoku grid must contain exactly 81 characters from 0-9 or '.'")
    w = World("sudoku")
    for r in range(9):
        for c in range(9):
            ch = grid[r * 9 + c]
            w.var(f"r{r}c{c}", [int(ch)] if ch in "123456789" else range(1, 10))
    for i in range(9):
        w.all_different([f"r{i}c{c}" for c in range(9)])
        w.all_different([f"r{r}c{i}" for r in range(9)])
    for br in range(3):
        for bc in range(3):
            w.all_different([f"r{br*3+r}c{bc*3+c}" for r in range(3) for c in range(3)])
    return w


def send_more_money():
    w = World("SEND+MORE=MONEY")
    L = "SENDMORY"
    w.vars(L, range(10)).all_different(list(L))
    w.vars(["c1", "c2", "c3"], [0, 1])
    w.forbid_values("S", [0]).forbid_values("M", [0])
    w.linear({"D": 1, "E": 1, "Y": -1, "c1": -10}, "==", 0)
    w.linear({"N": 1, "R": 1, "c1": 1, "E": -1, "c2": -10}, "==", 0)
    w.linear({"E": 1, "O": 1, "c2": 1, "N": -1, "c3": -10}, "==", 0)
    w.linear({"S": 1, "M": -9, "c3": 1, "O": -1}, "==", 0)  # S+M+c3 = O+10*M
    return w


def magic_square(n):
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ValueError("magic-square size must be a positive integer")
    w = World(f"magic-{n}x{n}")
    cells = [[f"m{r}{c}" for c in range(n)] for r in range(n)]
    flat = [x for row in cells for x in row]
    w.vars(flat, range(1, n * n + 1)).all_different(flat)
    s = n * (n * n + 1) // 2
    for i in range(n):
        w.linear({cells[i][j]: 1 for j in range(n)}, "==", s)
        w.linear({cells[j][i]: 1 for j in range(n)}, "==", s)
    w.linear({cells[i][i]: 1 for i in range(n)}, "==", s)
    w.linear({cells[i][n - 1 - i]: 1 for i in range(n)}, "==", s)
    return w


def knapsack(weights, values, cap):
    if len(weights) != len(values):
        raise ValueError("weights and values must have the same length")
    w = World("knapsack")
    names = [f"i{k}" for k in range(len(weights))]
    w.vars(names, [0, 1])
    w.linear(dict(zip(names, weights)), "<=", cap)
    return w, dict(zip(names, values))


def map_colouring():
    w = World("australia")
    regions = ["WA", "NT", "SA", "Q", "NSW", "V", "T"]
    w.vars(regions, ["red", "green", "blue"])
    for a, b in [("WA", "NT"), ("WA", "SA"), ("NT", "SA"), ("NT", "Q"), ("SA", "Q"),
                 ("SA", "NSW"), ("SA", "V"), ("Q", "NSW"), ("NSW", "V")]:
        w.forbid((a, b), lambda x, y: x == y)
    return w


HARDEST = "800000000003600000070090200050007000000045700000100030001000068008500010090000400"

KNAPSACK_TEXT = """\
world knapsack-in-the-forbid-language
var a b c d e in 0..1
require 12*a + 7*b + 11*c + 8*d + 9*e <= 26
maximize 24*a + 13*b + 23*c + 15*d + 16*e
"""


def _show_sudoku(sol):
    for r in range(9):
        if r % 3 == 0 and r:
            print("  ------+-------+------")
        row = []
        for c in range(9):
            if c % 3 == 0 and c:
                row.append("|")
            row.append(str(sol[f"r{r}c{c}"]))
        print("  " + " ".join(row))


def _timed(w, what):
    print(f"  [{what}] nodes={w.stats['nodes']} fails={w.stats['fails']} "
          f"time={w.stats['seconds']*1000:.1f} ms")


def demos():
    print(__doc__.split("Usage:")[0])
    print("① 8 queens: how many worlds survive?")
    q = queens(8); print("  survivors:", q.count()); _timed(q, "carve all")

    print("\n② 24 queens: first world")
    q = queens(24); s = q.first()
    print("  ", [s[f"q{i}"] for i in range(24)]); _timed(q, "first")

    print("\n③ The 'world's hardest' sudoku:")
    w = sudoku(HARDEST); _show_sudoku(w.first()); _timed(w, "sudoku")

    print("\n④ SEND + MORE = MONEY:")
    w = send_more_money(); s = w.first()
    num = lambda word: int("".join(str(s[ch]) for ch in word))
    print(f"   {num('SEND')} + {num('MORE')} = {num('MONEY')}"); _timed(w, "cryptarithm")

    print("\n⑤ Magic squares (global linear constraints):")
    w = magic_square(3); print("  3x3 worlds:", w.count()); _timed(w, "3x3")

    print("\n⑥ Optimisation by branch & bound — 0/1 knapsack, 30 items:")
    import random
    rnd = random.Random(1)
    wt = [rnd.randint(5, 40) for _ in range(30)]; vl = [rnd.randint(10, 90) for _ in range(30)]
    k, obj = knapsack(wt, vl, sum(wt) // 3)
    sol, val = k.optimize(obj); print("  optimum value:", val); _timed(k, "optimize")

    print("\n⑦ Chronograph: branch / merge / diff")
    A = World("A").var("x", range(1, 9)).forbid("x", lambda x: x % 2 == 1)
    B = A.branch("B").forbid("x", lambda x: x < 4)
    C = World("C").var("x", range(1, 9)).forbid("x", lambda x: x > 6)
    d = A.diff(B)
    print("  A only :", sorted(v["x"] for v in d["only_self"]), "| both:", sorted(v["x"] for v in d["both"]))
    print("  B ∩ C  :", sorted(v["x"] for v in B.merge(C).carve()))

    print("\n⑧ The Forbid language:")
    run_text(KNAPSACK_TEXT, out=lambda s: print("  " + s if not s.startswith("  ") else s))
    print("\n⟁ Forbid the impossible. The answer is what remains. ⟁")


def bench(repeat=3):
    """Measured timings (best of N). Returns [(name, result, ms, nodes)]."""
    import random
    rnd = random.Random(1)
    wt = [rnd.randint(5, 40) for _ in range(60)]; vl = [rnd.randint(10, 90) for _ in range(60)]
    jobs = [
        ("8 queens, all worlds", lambda: queens(8), lambda w: w.count()),
        ("24 queens, first world", lambda: queens(24), lambda w: "found" if w.first() else "none"),
        ("hardest sudoku", lambda: sudoku(HARDEST), lambda w: "solved" if w.first() else "none"),
        ("SEND+MORE=MONEY", lambda: send_more_money(), lambda w: "solved" if w.first() else "none"),
        ("magic square 3x3, all", lambda: magic_square(3), lambda w: w.count()),
        ("knapsack 60 items, optimum", lambda: knapsack(wt, vl, sum(wt) // 3)[0],
         lambda w: w.optimize(knapsack(wt, vl, sum(wt) // 3)[1])[1]),
    ]
    rows = []
    for name, make, go in jobs:
        best_ms, res, nodes = None, None, 0
        for _ in range(repeat):
            w = make()
            t0 = time.perf_counter(); res = go(w); ms = (time.perf_counter() - t0) * 1000
            if best_ms is None or ms < best_ms:
                best_ms, nodes = ms, w.stats["nodes"]
        rows.append((name, res, best_ms, nodes))
    return rows


def tests():
    escaped_quote = r'require x == "a\"#b" # trailing comment'
    assert _strip_comment(escaped_quote) == r'require x == "a\"#b" '
    try:
        knapsack([1, 2], [10], 2)
        raise AssertionError("knapsack accepted mismatched weights and values")
    except ValueError:
        pass
    assert queens(8).count() == 92 and queens(6).count() == 4
    s = sudoku(HARDEST).first()
    for invalid_grid in ("123", "0" * 80 + "x", "0" * 82):
        try:
            sudoku(invalid_grid)
            raise AssertionError("malformed Sudoku grid was accepted")
        except ValueError:
            pass
    for invalid_size in (0, -1, True, 1.5):
        try:
            magic_square(invalid_size)
            raise AssertionError(f"invalid magic-square size was accepted: {invalid_size!r}")
        except ValueError:
            pass
    for i in range(9):
        assert sorted(s[f"r{i}c{c}"] for c in range(9)) == list(range(1, 10))
        assert sorted(s[f"r{r}c{i}"] for r in range(9)) == list(range(1, 10))
    t = send_more_money().first()
    num = lambda word: int("".join(str(t[ch]) for ch in word))
    assert num("SEND") + num("MORE") == num("MONEY") == 10652
    assert map_colouring().count() == 18
    assert magic_square(3).count() == 8
    assert World("e").var("x", [1, 2]).forbid("x", lambda x: True).first() is None
    redeclared = World("redeclared").var("x", [1, 2]).require("x", lambda x: x == 1)
    try:
        redeclared.var("x", [2])
        raise AssertionError("var() silently replaced an existing variable domain")
    except ValueError:
        pass
    assert redeclared.first() == {"x": 1}
    A = World("A").var("x", range(1, 9)).forbid("x", lambda x: x % 2 == 1)
    B = A.branch().forbid("x", lambda x: x < 4)
    assert sorted(w["x"] for w in A.merge(B).carve()) == [4, 6, 8]
    assert len(A.diff(B)["only_self"]) == 1 and len(A.diff(B)["both"]) == 3
    ordered_left = World("left").vars(["z", "a"], [0, 1])
    ordered_right = World("right").vars(["m", "a"], [0, 1])
    merged_order = ordered_left.merge(ordered_right)
    assert list(merged_order._dom) == ["z", "a", "m"]
    # linear + optimisation vs. dynamic programming
    import random
    rnd = random.Random(7)
    for _ in range(5):
        n = 14
        wt = [rnd.randint(3, 30) for _ in range(n)]; vl = [rnd.randint(5, 60) for _ in range(n)]
        cap = sum(wt) // 3
        dp = [0] * (cap + 1)
        for a, b in zip(wt, vl):
            for c in range(cap, a - 1, -1):
                dp[c] = max(dp[c], dp[c - a] + b)
        k, obj = knapsack(wt, vl, cap)
        sol, val = k.optimize(obj)
        assert val == dp[cap], (val, dp[cap])
        assert sum(wt[int(v[1:])] * x for v, x in sol.items()) <= cap
        sol2, val2 = k.optimize({v: -c for v, c in obj.items()}, maximize=False)
        assert val2 == -dp[cap]
    # Differential optimization checks cover negative domains, mixed-sign
    # coefficients, and all supported linear operators against brute force.
    optimization_rng = random.Random(0x4F505449)
    optimization_domain = tuple(range(-2, 4))
    optimization_names = ("oa", "ob", "oc", "od")
    for case in range(32):
        coefficients = {
            name: optimization_rng.randint(-3, 3)
            for name in optimization_names
        }
        if not any(coefficients.values()):
            coefficients["oa"] = 1
        operator = optimization_rng.choice(("<=", ">=", "=="))
        rhs = optimization_rng.randint(-8, 8)
        objective = {
            name: optimization_rng.randint(-5, 5)
            for name in optimization_names
        }
        objective[None] = optimization_rng.randint(-9, 9)
        candidate = World(f"optimization-differential-{case}").vars(
            optimization_names, optimization_domain
        ).linear(coefficients, operator, rhs)
        feasible_values = []
        for values in product(optimization_domain, repeat=len(optimization_names)):
            total = sum(coefficients[name] * value
                        for name, value in zip(optimization_names, values))
            valid = (
                total <= rhs if operator == "<="
                else total >= rhs if operator == ">="
                else total == rhs
            )
            if valid:
                feasible_values.append(
                    sum(objective[name] * value
                        for name, value in zip(optimization_names, values))
                    + objective[None]
                )
        for maximize in (True, False):
            solution, actual = candidate.optimize(objective, maximize=maximize)
            expected = (
                (max(feasible_values) if maximize else min(feasible_values))
                if feasible_values else None
            )
            assert actual == expected, (
                case, coefficients, operator, rhs, objective,
                maximize, actual, expected, solution
            )

    # Deep searches must not mutate the process-global recursion limit or
    # depend on Python's recursive call stack.
    import sys
    recursion_limit = sys.getrecursionlimit()
    deep = World("deep-search").vars([f"x{i}" for i in range(1500)], [0, 1])
    deep_solution = deep.first()
    assert deep_solution is not None and len(deep_solution) == 1500
    assert sys.getrecursionlimit() == recursion_limit
    deep_optimum, deep_value = deep.optimize({f"x{i}": 0 for i in range(1500)})
    assert deep_optimum is not None and len(deep_optimum) == 1500 and deep_value == 0
    assert sys.getrecursionlimit() == recursion_limit

    # Integer branch-and-bound must not round large objective values through float.
    large = World("large-integer-optimum").vars(["x", "y"], [0, 1])
    large.forbid(["x", "y"], lambda x, y: x == y)
    solution, value = large.optimize({"x": 10**18, "y": 10**18 + 1})
    assert value == 10**18 + 1 and solution == {"x": 0, "y": 1}

    # Non-finite numeric inputs must be rejected before propagation/search.
    try:
        World("bad-linear").var("x", [0, 1]).linear({"x": float("nan")}, "<=", 1)
        raise AssertionError("non-finite linear coefficient was accepted")
    except ValueError:
        pass

    # Differential linear-propagation checks against exhaustive enumeration.
    linear_rng = random.Random(0x4E4948494C)
    linear_domain = tuple(range(-2, 4))
    linear_names = ("a", "b", "c", "d")
    for case in range(128):
        coefficients = {name: linear_rng.randint(-3, 3) for name in linear_names}
        if not any(coefficients.values()):
            coefficients["a"] = 1
        operator = linear_rng.choice(("<=", ">=", "=="))
        rhs = linear_rng.randint(-8, 8)
        candidate = World(f"linear-differential-{case}").vars(
            linear_names, linear_domain
        ).linear(coefficients, operator, rhs)
        actual = {
            tuple(solution[name] for name in linear_names)
            for solution in candidate.carve()
        }
        expected = set()
        for values in product(linear_domain, repeat=len(linear_names)):
            total = sum(coefficients[name] * value
                        for name, value in zip(linear_names, values))
            valid = (
                total <= rhs if operator == "<="
                else total >= rhs if operator == ">="
                else total == rhs
            )
            if valid:
                expected.add(values)
        assert actual == expected, (
            case, coefficients, operator, rhs,
            sorted(actual), sorted(expected)
        )

    # Forbid source files are bounded before statement parsing.
    try:
        load("x" * (MAX_SOURCE_BYTES + 1))
        raise AssertionError("oversized Forbid source was accepted")
    except ValueError as exc:
        assert "source exceeds" in str(exc)

    # Materialized domains are bounded for both the public API and the DSL.
    try:
        World("oversized-api-domain").var("x", range(MAX_DOMAIN_VALUES + 1))
        raise AssertionError("oversized API domain was accepted")
    except ValueError as exc:
        assert "MAX_DOMAIN_VALUES" in str(exc)

    # vars() must reuse one-shot iterables for every variable and fail
    # atomically when the shared domain exceeds the materialization cap.
    generated = World("generator-domain").vars(
        ("x", "y"), (value for value in (1, 2, 3))
    )
    assert generated._dom["x"] == generated._dom["y"] == frozenset((1, 2, 3))
    assert generated.count() == 9
    atomic = World("atomic-vars").var("existing", (0, 1))
    try:
        atomic.vars(("new", "also_new"), range(MAX_DOMAIN_VALUES + 1))
        raise AssertionError("vars accepted an oversized shared domain")
    except ValueError as exc:
        assert "MAX_DOMAIN_VALUES" in str(exc)
    assert "new" not in atomic._dom and "also_new" not in atomic._dom

    # Public optimization inputs and DSL solve goals are validated explicitly.
    for invalid_objective in (None, [], "x"):
        try:
            World("bad-objective").optimize(invalid_objective)
            raise AssertionError("invalid objective container was accepted")
        except TypeError:
            pass
    try:
        World("bad-direction").optimize({}, maximize=1)
        raise AssertionError("non-boolean optimization direction was accepted")
    except TypeError:
        pass
    for invalid_goal in ("solve", "best", "unknown"):
        try:
            load(f"solve {invalid_goal}")
            raise AssertionError(f"invalid solve goal was accepted: {invalid_goal}")
        except ValueError:
            pass
    try:
        load(None)
        raise AssertionError("non-string Forbid source was accepted")
    except TypeError:
        pass
    for source in (
        f"var x in 0..{MAX_DOMAIN_VALUES}",
        "var x in 3..1",
    ):
        try:
            load(source)
            raise AssertionError(f"invalid variable domain was accepted: {source}")
        except ValueError:
            pass
    bounded, _, _ = load(f"var x in 0..{MAX_DOMAIN_VALUES - 1}")
    assert bounded.count() == MAX_DOMAIN_VALUES

    # Enumeration limits are strict and zero means no results.
    limited = World("limited").var("x", [1, 2])
    assert list(limited.carve(0)) == []
    assert limited.count(0) == 0
    assert limited.best(lambda world: world["x"], limit=0) == (None, None)
    assert limited.diff(limited, limit=0) == {
        "only_self": [], "only_other": [], "both": []
    }
    for bad_limit in (-1, 1.5, True, "2"):
        try:
            limited.count(bad_limit)
            raise AssertionError(f"invalid limit accepted: {bad_limit!r}")
        except ValueError:
            pass
    try:
        limited.diff({}, limit=1)
        raise AssertionError("diff accepted a non-World operand")
    except TypeError:
        pass

    # Empty worlds have one valid assignment: the empty mapping. Do not
    # confuse that solution with an unsatisfiable problem in CLI output.
    empty_out = []
    run_text("world empty\nsolve first", empty_out.append)
    assert "{}" in "\n".join(empty_out)
    empty_opt_out = []
    run_text("world empty\nmaximize 0\nsolve first", empty_opt_out.append)
    assert "optimum = 0" in "\n".join(empty_opt_out)
    assert "{}" in "\n".join(empty_opt_out)

    # Hash characters inside quoted string literals are not comments.
    quoted_hash, _, _ = load('var x in 1..3\nforbid x == "1#2"')
    assert quoted_hash.count() == 3
    quoted_quote, _, _ = load("var x in 1..3\nforbid x == '1#2' # trailing comment")
    assert quoted_quote.count() == 3

    # Public API validation must fail before partially mutating a world.
    stable = World("stable").var("kept", (1, 2))
    try:
        stable.vars(("new", "new"), (3, 4))
        raise AssertionError("duplicate variable names were accepted")
    except ValueError:
        pass
    assert list(stable._dom) == ["kept"]
    for invalid_predicate in (None, 1, "callable"):
        try:
            stable.forbid("kept", invalid_predicate)
            raise AssertionError("non-callable forbid predicate was accepted")
        except TypeError:
            pass
        try:
            stable.require("kept", invalid_predicate)
            raise AssertionError("non-callable require predicate was accepted")
        except TypeError:
            pass
    for invalid_score in (None, 1):
        try:
            stable.best(invalid_score)
            raise AssertionError("non-callable score was accepted")
        except TypeError:
            pass
    try:
        stable.merge({})
        raise AssertionError("merge accepted a non-World operand")
    except TypeError:
        pass
    try:
        stable.forbid_values("missing", [1])
        raise AssertionError("forbid_values accepted an undeclared variable")
    except KeyError:
        pass

    # Forbid parsing accepts general whitespace but rejects ambiguous or
    # malformed declarations, duplicate variables, and non-finite literals.
    spaced, _, _ = load("world   spaced\nvar\tx y\tin\t0..1\nrequire\tx != y")
    assert spaced.count() == 2
    for invalid_source in (
        "var x-x in 0..1",
        "var class in 0..1",
        "var abs in 0..1",
        "var x x in 0..1",
        "var x in 0..1\nvar x in 2..3",
        "world one\nworld two",
        "all_different",
        "require",
        "maximize",
        "var x in 0..1\nmaximize x + missing",
        "var x in 0..1\nforbid x < 1e999",
    ):
        try:
            load(invalid_source)
            raise AssertionError(f"invalid Forbid source was accepted: {invalid_source!r}")
        except (ValueError, SyntaxError):
            pass

    # the Forbid language
    out = []
    run_text(KNAPSACK_TEXT, out.append)
    assert "optimum = 51" in "\n".join(out)

    # Constant terms in language objectives must be included in the reported
    # optimum for both maximization and minimization.
    offset_max = []
    run_text("var x in 1..3\nmaximize 2*x + 7", offset_max.append)
    assert "optimum = 13" in "\n".join(offset_max)
    offset_min = []
    run_text("var x in 1..3\nminimize 2*x + 7", offset_min.append)
    assert "optimum = 9" in "\n".join(offset_min)
    constant_only = []
    run_text("world constant\nmaximize 42", constant_only.append)
    assert "optimum = 42" in "\n".join(constant_only)

    try:
        load("var x in 1..3\nrequire __import__('os').system('x') == 0")
        raise AssertionError("unsafe expression was accepted")
    except ValueError:
        pass
    for unsafe in (
        "forbid [x for x in range(3)] == []",
        "forbid (x := 1) == 1",
        "forbid x ** y == 1",
    ):
        try:
            load("var x in 1..3\n" + unsafe)
            raise AssertionError(f"unsafe expression was accepted: {unsafe}")
        except ValueError:
            pass
    ranged, _, _ = load("var x in 1..3\nforbid sum(range(20001)) == x")
    try:
        ranged.first()
        raise AssertionError("oversized range was evaluated")
    except ValueError:
        pass
    print("all tests passed ✔")


if __name__ == "__main__":
    # The CLI emits Unicode symbols in its status and demo output. Windows
    # consoles may otherwise default to a legacy code page (for example cp1252).
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            except (OSError, ValueError):
                pass

    if "--test" in sys.argv:
        tests()
    elif "--bench" in sys.argv:
        print(f"{'problem':32} {'result':>8} {'ms':>9} {'nodes':>8}")
        for n, r, ms, nd in bench():
            print(f"{n:32} {str(r):>8} {ms:9.1f} {nd:8d}")
    elif len(sys.argv) >= 3 and sys.argv[1] == "run":
        with open(sys.argv[2], encoding="utf-8") as fh:
            run_text(fh.read(MAX_SOURCE_BYTES + 1))
    else:
        demos()
