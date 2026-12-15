"""An independent model of the same kernel services, for differential testing.

It shares no code and no data structures with ``rehearse.kernel``.  A program is
a tuple of thread scripts (see guest/ops.c).  ``terminals()`` walks the complete
state space with a visited set and returns every state in which nothing can run:
a frozenset of (thread, wait) pairs, empty when all threads finished.
"""
from __future__ import annotations

import random
import re

OP = re.compile(r"W\d\d|[LUGBPDSR!]\d|A")


def parse(script: str) -> list[str]:
    ops = OP.findall(script)
    assert "".join(ops) == script, script
    return ops


def _put(d: tuple, key, value) -> tuple:
    """A dict as a sorted tuple, without entries that hold the default."""
    e = dict(d)
    if value:
        e[key] = value
    else:
        e.pop(key, None)
    return tuple(sorted(e.items()))


def terminals(scripts) -> set[frozenset]:
    code = [parse(s) for s in scripts]
    n = len(code)
    # state: pc, wait, rcvid (client thread + 1) per thread;
    #        mutex owner+1, mutex queue, condvar queue, semaphore value, semaphore
    #        queue, channel queue (client+1, or 0 for a pulse), channel receivers
    start = ((0,) * n, ("",) * n, (0,) * n, (), (), (), (), (), (), ())
    seen, todo, ends = {start}, [start], set()
    while todo:
        st = todo.pop()
        ready = [i for i in range(n)
                 if st[1][i].startswith("*") or (not st[1][i] and st[0][i] < len(code[i]))]
        if not ready:
            ends.add(frozenset((i, w) for i, w in enumerate(st[1]) if w))
            continue
        for i in ready:
            nxt = _step(st, i, code)
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return ends


def _step(st, i, code):
    pc, wait, rcv, own, mq, cq, sv, sq, chq, chr_ = st
    pc, wait, rcv = list(pc), list(wait), list(rcv)

    def lock(t, m):
        nonlocal own, mq
        o = dict(own).get(m, 0)
        if o == 0:
            own = _put(own, m, t + 1)
            wait[t] = ""
        elif o != t + 1:  # a relock fails with EDEADLK and changes nothing
            mq = _put(mq, m, dict(mq).get(m, ()) + (t,))
            wait[t] = f"L{m}"

    def unlock(t, m):
        nonlocal own, mq
        if dict(own).get(m, 0) != t + 1:
            return
        q = dict(mq).get(m, ())
        own = _put(own, m, q[0] + 1 if q else 0)
        if q:
            wait[q[0]] = ""
            mq = _put(mq, m, q[1:])

    if wait[i].startswith("*"):  # signalled: compete for the mutex again
        lock(i, wait[i][1])
        return tuple(pc), tuple(wait), tuple(rcv), own, mq, cq, sv, sq, chq, chr_
    op = code[i][pc[i]]
    pc[i] += 1
    k, x = op[0], op[1:2]
    if k == "L":
        lock(i, x)
    elif k == "U":
        unlock(i, x)
    elif k == "W":
        if dict(own).get(op[2], 0) == i + 1:
            unlock(i, op[2])
            cq = _put(cq, x, dict(cq).get(x, ()) + ((i, op[2]),))
            wait[i] = f"W{x}"
    elif k in "GB":
        q = dict(cq).get(x, ())
        wake = q if k == "B" else q[:1]
        for t, m in wake:
            wait[t] = "*" + m
        cq = _put(cq, x, q[len(wake):])
    elif k == "P":
        q = dict(sq).get(x, ())
        if q:
            wait[q[0]] = ""
            sq = _put(sq, x, q[1:])
        else:
            sv = _put(sv, x, dict(sv).get(x, 0) + 1)
    elif k == "D":
        v = dict(sv).get(x, 0)
        if v:
            sv = _put(sv, x, v - 1)
        else:
            sq = _put(sq, x, dict(sq).get(x, ()) + (i,))
            wait[i] = f"D{x}"
    elif k in "S!":
        item = i + 1 if k == "S" else 0
        r = dict(chr_).get(x, ())
        if r:  # the most recent receiver gets it (LIFO)
            chr_ = _put(chr_, x, r[:-1])
            wait[r[-1]] = ""
            rcv[r[-1]] = item
            if item:
                wait[i] = f"REPLY{x}"
        else:
            chq = _put(chq, x, dict(chq).get(x, ()) + (item,))
            if item:
                wait[i] = f"S{x}"
    elif k == "R":
        q = dict(chq).get(x, ())
        if q:
            chq = _put(chq, x, q[1:])
            rcv[i] = q[0]
            if q[0]:
                wait[q[0] - 1] = f"REPLY{x}"
        else:
            chr_ = _put(chr_, x, dict(chr_).get(x, ()) + (i,))
            wait[i] = f"R{x}"
    elif k == "A":
        if rcv[i]:
            wait[rcv[i] - 1] = ""
        rcv[i] = 0
    return tuple(pc), tuple(wait), tuple(rcv), own, mq, cq, sv, sq, chq, chr_


# ------------------------------------------------------ random small programs
def generate(rng: random.Random, max_ops: int = 9) -> tuple[str, ...]:
    """Two or three threads built from the idioms real code uses."""
    def piece() -> str:
        a, b = rng.sample("01", 2)
        return rng.choice([
            f"L{a}U{a}", f"L{a}L{b}U{b}U{a}", f"S{a}", f"R{a}A", f"L{a}S{b}U{a}", f"R{a}L{b}U{b}A",
            f"!{a}", f"R{a}", f"P{a}", f"D{a}", f"L{a}W{b}{a}U{a}", f"L{a}G{b}U{a}", f"G{a}",
            f"L{a}B{b}U{a}", f"R{a}S{b}A", f"L{a}P{b}U{a}", f"L{a}D{b}U{a}", f"L{a}R{b}AU{a}"])

    while True:
        prog = tuple("".join(piece() for _ in range(rng.randint(1, 2)))
                     for _ in range(rng.choice((2, 2, 3))))
        if sum(len(parse(s)) for s in prog) <= max_ops:
            return prog
