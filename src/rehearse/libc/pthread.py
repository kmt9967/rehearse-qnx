"""POSIX threads and synchronisation on top of the kernel model."""
from __future__ import annotations

import struct

from .. import kernel as K
from ..machine import DEFAULT_STACK, Call, api
from .timers import arm_until

MUTEX_INIT = 0x80000000
# Doc (pthread_mutexattr_settype): DEFAULT is treated the same as ERRORCHECK
KINDS = {0: "errorcheck", 1: "errorcheck", 2: "recursive", 3: "normal"}
PROTO = {0: "inherit", 1: "none", 2: "protect"}


# --------------------------------------------------------- object lookup
def _obj(g, kind: str, addr: int, make):
    """The model object behind a guest address, created on first use so that
    statically initialised objects work."""
    key = (kind, addr)
    if key not in g.proc.sync:
        g.proc.sync[key] = make()
    return g.proc.sync[key]


def mutex(g, p: int) -> K.Mutex:
    return _obj(g, "mutex", p, lambda: K.Mutex(p, g.name_of(p, "mutex")))


def condvar(g, p: int) -> K.Condvar:
    return _obj(g, "cond", p, lambda: K.Condvar(p, g.name_of(p, "condvar")))


def semaphore(g, p: int) -> K.Semaphore:
    return _obj(g, "sem", p, lambda: K.Semaphore(p, g.name_of(p, "sem"), g.u32(p)))


def rwlock(g, p: int) -> K.RwLock:
    return _obj(g, "rw", p, lambda: K.RwLock(p, g.name_of(p, "rwlock")))


def _destroy(kind: str):
    def handler(c, p):
        o = c.t.proc.sync.get((kind, p))
        if o is not None and (getattr(o, "waiters", None) or getattr(o, "owner", None)):
            return K.Err(K.EBUSY)
        c.t.proc.sync.pop((kind, p), None)
        return 0
    return handler


# --------------------------------------------------------------- threads
def _attr(g, p: int) -> dict:
    return g.libc.setdefault("attr", {}).setdefault(p, dict(
        stack=DEFAULT_STACK, detached=0, inherit=True, prio=10, policy=2))


@api("pthread_attr_init pthread_attr_destroy", "p")
def pthread_attr_init(c, a):
    c.g.libc.setdefault("attr", {}).pop(a, None)
    return 0


@api("pthread_attr_setdetachstate", "pi")
def attr_detach(c, a, v):
    _attr(c.g, a)["detached"] = v
    return 0


@api("pthread_attr_setstacksize", "pp")
def attr_stack(c, a, v):
    _attr(c.g, a)["stack"] = v
    return 0


@api("pthread_attr_getstacksize", "pp")
def attr_getstack(c, a, out):
    c.g.w64(out, _attr(c.g, a)["stack"])
    return 0


@api("pthread_attr_setinheritsched", "pi")
def attr_inherit(c, a, v):
    _attr(c.g, a)["inherit"] = v == 0
    return 0


@api("pthread_attr_setschedpolicy", "pi")
def attr_policy(c, a, v):
    _attr(c.g, a)["policy"] = v
    return 0


@api("pthread_attr_setschedparam", "pp")
def attr_param(c, a, param):
    _attr(c.g, a)["prio"] = c.g.i32(param)
    return 0


@api("pthread_attr_getschedparam", "pp")
def attr_getparam(c, a, param):
    p = _attr(c.g, a)["prio"]
    c.g.write(param, struct.pack("<ii", p, p) + bytes(40))
    return 0


@api("pthread_create", "pppp", visible=True, style="pos")
def pthread_create(c, out, attr, fn, arg):
    a = _attr(c.g, attr) if attr else dict(stack=DEFAULT_STACK, detached=0, inherit=True)
    prio, policy = (c.t.base_prio, c.t.policy) if a["inherit"] else (a["prio"], a["policy"])
    if not 1 <= prio <= 255:
        return K.Err(K.EINVAL)
    name = c.g.where(fn + 1)["symbol"].split("+")[0]
    t = c.k.thread_create(c.t, c.t.proc, prio, policy, name)
    t.detached = bool(a["detached"])
    c.g.start_thread(t, fn, [arg], max(a["stack"], 16384))
    if out:
        c.g.w32(out, t.tid)
    return 0


@api("pthread_join", "ip", visible=True, style="pos")
def pthread_join(c, tid, out):
    r = yield c.k.join(c.t, tid)
    if isinstance(r, K.Err):
        return r
    if out:
        c.g.w64(out, r[1] or 0)
    return 0


@api("pthread_timedjoin", "ipp", visible=True, style="pos")
def pthread_timedjoin(c, tid, out, abstime):
    arm_until(c, K.JOIN, abstime)
    return pthread_join(c, tid, out)


def _thread(c, tid: int):
    if tid == 0:
        return c.t
    return next((x for x in c.t.proc.threads if x.tid == tid and x.alive), None)


@api("pthread_detach", "i", visible=True, style="pos")
def pthread_detach(c, tid):
    t = next((x for x in c.t.proc.threads if x.tid == tid), None)
    if t is None:
        return K.Err(K.ESRCH)
    t.detached = True
    return 0


@api("pthread_self gettid", "")
def pthread_self(c):
    return c.t.tid


@api("pthread_equal", "ii")
def pthread_equal(c, a, b):
    return int(a == b)


@api("pthread_exit", "p", "v", True)
def pthread_exit(c, value):
    for _ in range(4):  # PTHREAD_DESTRUCTOR_ITERATIONS
        for key, fn in has_destructors(c.t):
            arg, c.t.ctx.tls[key] = c.t.ctx.tls[key], 0
            yield Call(fn, [arg])
    c.k.thread_exit(c.t, value)
    return 0


def has_destructors(t: K.Thread) -> list[tuple[int, int]]:
    """(key, destructor) for every thread-specific value that needs cleaning up."""
    dtors = t.proc.ctx.libc.get("dtors", {})
    return [(k, dtors[k]) for k, v in t.ctx.tls.items() if v and dtors.get(k)]


@api("sched_yield SchedYield", "", visible=True)
def sched_yield(c):
    c.t.ready_seq, c.t.yielded = c.k.seq(), True
    return 0


@api("pthread_setname_np", "ip", style="pos")
def pthread_setname(c, tid, name):
    t = _thread(c, tid)
    if t is None:
        return K.Err(K.ESRCH)
    c.k.rename(t, c.g.cstr(name).decode(errors="replace"))
    return 0


@api("pthread_getname_np", "ipi", style="pos")
def pthread_getname(c, tid, buf, n):
    t = _thread(c, tid)
    if t is None:
        return K.Err(K.ESRCH)
    c.g.write(buf, t.name.encode()[:max(n - 1, 0)] + b"\0")
    return 0


def _set_prio(c, tid, prio, policy=None):
    t = _thread(c, tid)
    if t is None:
        return K.Err(K.ESRCH)
    if not 1 <= prio <= 255:
        return K.Err(K.EINVAL)
    c.k.set_priority(t, prio, policy)
    return 0


@api("pthread_setschedprio", "ii", visible=True, style="pos")
def pthread_setschedprio(c, tid, prio):
    return _set_prio(c, tid, prio)


@api("pthread_setschedparam", "iip", visible=True, style="pos")
def pthread_setschedparam(c, tid, policy, param):
    return _set_prio(c, tid, c.g.i32(param), policy)


@api("pthread_getschedparam", "ipp", style="pos")
def pthread_getschedparam(c, tid, policy, param):
    t = _thread(c, tid)
    if t is None:
        return K.Err(K.ESRCH)
    if policy:
        c.g.w32(policy, t.policy)
    c.g.write(param, struct.pack("<ii", t.base_prio, t.eff_prio) + bytes(40))
    return 0


@api("sched_get_priority_max", "i")
def prio_max(c, policy):
    return 255


@api("sched_get_priority_min", "i")
def prio_min(c, policy):
    return 1


@api("ThreadCtl ThreadCtl_r", "ip", style="errno")
def thread_ctl(c, cmd, data):
    return 0  # I/O privilege and run-mask requests do not affect the model


# ------------------------------------------------------- sync attributes
@api("pthread_mutexattr_init pthread_condattr_init pthread_rwlockattr_init "
     "pthread_barrierattr_init", "p")
def syncattr_init(c, a):
    c.g.write(a, bytes(32))
    c.g.libc.setdefault("sattr", {})[a] = {}
    return 0


@api("pthread_mutexattr_destroy pthread_condattr_destroy pthread_rwlockattr_destroy "
     "pthread_barrierattr_destroy", "p")
def syncattr_destroy(c, a):
    c.g.libc.setdefault("sattr", {}).pop(a, None)
    return 0


def _sattr(g, p: int) -> dict:
    return g.libc.setdefault("sattr", {}).setdefault(p, {}) if p else {}


def _attr_setter(name: str):
    def handler(c, a, v):
        _sattr(c.g, a)[name] = v
        return 0
    return handler


for _fn, _field in (("pthread_mutexattr_settype", "type"),
                    ("pthread_mutexattr_setprotocol", "protocol"),
                    ("pthread_mutexattr_setprioceiling", "ceiling"),
                    ("pthread_mutexattr_setrobust", "robust"),
                    ("pthread_condattr_setclock", "clock")):
    api(_fn, "pi")(_attr_setter(_field))


@api("pthread_mutexattr_setpshared pthread_condattr_setpshared "
     "pthread_rwlockattr_setpshared", "pi")
def set_pshared(c, a, v):
    if v:
        c.m.unsupported = "process-shared synchronisation objects are not modelled"
    return 0


# ----------------------------------------------------------------- mutex
@api("pthread_mutex_init", "pp", style="pos")
def pthread_mutex_init(c, p, attr):
    a = _sattr(c.g, attr)
    c.g.write(p, struct.pack("<II", MUTEX_INIT, 0))
    c.t.proc.sync[("mutex", p)] = K.Mutex(
        p, c.g.name_of(p, "mutex"), protocol=PROTO.get(a.get("protocol", 0), "inherit"),
        kind=KINDS.get(a.get("type", 0), "errorcheck"), ceiling=a.get("ceiling", 0),
        robust=bool(a.get("robust", 0)))
    return 0


api("pthread_mutex_destroy", "p", visible=True, style="pos")(_destroy("mutex"))


@api("pthread_mutex_lock pthread_spin_lock SyncMutexLock_r", "p", visible=True, style="pos")
def pthread_mutex_lock(c, p):
    return c.k.mutex_lock(c.t, mutex(c.g, p))


@api("pthread_mutex_trylock pthread_spin_trylock", "p", visible=True, style="pos")
def pthread_mutex_trylock(c, p):
    return c.k.mutex_trylock(c.t, mutex(c.g, p))


@api("pthread_mutex_timedlock", "pp", visible=True, style="pos")
def pthread_mutex_timedlock(c, p, ts):
    arm_until(c, K.MUTEX, ts)
    r = c.k.mutex_lock(c.t, mutex(c.g, p))
    c.t.armed_timeout = None
    return r


@api("pthread_mutex_unlock pthread_spin_unlock SyncMutexUnlock_r", "p", visible=True, style="pos")
def pthread_mutex_unlock(c, p):
    return c.k.mutex_unlock(c.t, mutex(c.g, p))


@api("pthread_mutex_consistent", "p")
def pthread_mutex_consistent(c, p):
    return 0


@api("pthread_spin_init", "pi")
def pthread_spin_init(c, p, shared):
    # Modelled as a mutex without priority inheritance.
    c.t.proc.sync[("mutex", p)] = K.Mutex(p, c.g.name_of(p, "spin"), "none", "normal")
    return 0


api("pthread_spin_destroy", "p")(_destroy("mutex"))


# --------------------------------------------------------------- condvar
@api("pthread_cond_init", "pp")
def pthread_cond_init(c, p, attr):
    cid = _sattr(c.g, attr).get("clock", 0)
    c.t.proc.sync[("cond", p)] = K.Condvar(p, c.g.name_of(p, "condvar"), clock=cid)
    c.g.write(p, struct.pack("<II", cid, 0xFFFFFFFB))
    return 0


api("pthread_cond_destroy", "p", visible=True, style="pos")(_destroy("cond"))


@api("pthread_cond_wait", "pp", visible=True, style="pos")
def pthread_cond_wait(c, p, mp):
    m = mutex(c.g, mp)
    r = yield c.k.cond_wait(c.t, condvar(c.g, p), m)
    if isinstance(r, K.Err) and r == K.EPERM:
        return r
    r2 = yield c.k.mutex_lock(c.t, m)  # re-acquired before returning
    return r if isinstance(r, K.Err) and r else r2


@api("pthread_cond_timedwait", "ppp", visible=True, style="pos")
def pthread_cond_timedwait(c, p, mp, ts):
    arm_until(c, K.CONDVAR, ts, condvar(c.g, p).clock)
    return pthread_cond_wait(c, p, mp)


@api("pthread_cond_signal", "p", visible=True, style="pos")
def pthread_cond_signal(c, p):
    return c.k.cond_signal(c.t, condvar(c.g, p))


@api("pthread_cond_broadcast", "p", visible=True, style="pos")
def pthread_cond_broadcast(c, p):
    return c.k.cond_signal(c.t, condvar(c.g, p), True)


# ------------------------------------------------------------ semaphores
@api("sem_init", "piu", style="errno")
def sem_init(c, p, shared, value):
    c.g.write(p, struct.pack("<II", value, 0xFFFFFFFE))
    c.t.proc.sync[("sem", p)] = K.Semaphore(p, c.g.name_of(p, "sem"), value)
    if shared:
        c.m.unsupported = "process-shared semaphores are not modelled"
    return 0


api("sem_destroy", "p", visible=True, style="errno")(_destroy("sem"))


@api("sem_wait", "p", visible=True, style="errno")
def sem_wait(c, p):
    return c.k.sem_wait(c.t, semaphore(c.g, p))


@api("sem_trywait", "p", visible=True, style="errno")
def sem_trywait(c, p):
    return c.k.sem_trywait(c.t, semaphore(c.g, p))


@api("sem_timedwait", "pp", visible=True, style="errno")
def sem_timedwait(c, p, ts):
    arm_until(c, K.SEM, ts)
    r = c.k.sem_wait(c.t, semaphore(c.g, p))
    c.t.armed_timeout = None
    return r


@api("sem_post", "p", visible=True, style="errno")
def sem_post(c, p):
    return c.k.sem_post(c.t, semaphore(c.g, p))


@api("sem_getvalue", "pp", style="errno")
def sem_getvalue(c, p, out):
    c.g.w32(out, semaphore(c.g, p).value)
    return 0


# ------------------------------------------------------- barrier, rwlock
@api("pthread_barrier_init", "ppu", style="pos")
def barrier_init(c, p, attr, n):
    if n == 0:
        return K.Err(K.EINVAL)
    c.t.proc.sync[("bar", p)] = K.Barrier(p, c.g.name_of(p, "barrier"), n)
    return 0


api("pthread_barrier_destroy", "p", visible=True, style="pos")(_destroy("bar"))


@api("pthread_barrier_wait", "p", visible=True, style="pos")
def barrier_wait(c, p):
    b = c.t.proc.sync.get(("bar", p))
    return c.k.barrier_wait(c.t, b) if b else K.Err(K.EINVAL)


@api("pthread_rwlock_init", "pp")
def rwlock_init(c, p, attr):
    c.t.proc.sync[("rw", p)] = K.RwLock(p, c.g.name_of(p, "rwlock"))
    return 0


api("pthread_rwlock_destroy", "p", visible=True, style="pos")(_destroy("rw"))


def _rw(kind: str, block: bool):
    return lambda c, p: c.k.rw_lock(c.t, rwlock(c.g, p), kind, block)


for _fn, _kind, _block in (("rdlock", "r", True), ("wrlock", "w", True),
                           ("tryrdlock", "r", False), ("trywrlock", "w", False)):
    api(f"pthread_rwlock_{_fn}", "p", visible=True, style="pos")(_rw(_kind, _block))


@api("pthread_rwlock_unlock", "p", visible=True, style="pos")
def rw_unlock(c, p):
    return c.k.rw_unlock(c.t, rwlock(c.g, p))


# ------------------------------------------------------------ once, keys
@api("pthread_once", "pp", visible=True, style="pos")
def pthread_once(c, once, fn):
    m = _obj(c.g, "once", once, lambda: K.Mutex(once, c.g.name_of(once, "once"), kind="normal"))
    r = yield c.k.mutex_lock(c.t, m)
    if isinstance(r, K.Err) and r:
        return r
    if not c.g.libc.setdefault("once", {}).get(once):
        yield Call(fn)
        c.g.libc["once"][once] = True
    c.k.mutex_unlock(c.t, m)
    return 0


@api("pthread_key_create", "pp")
def key_create(c, out, dtor):
    n = c.g.libc["nkeys"] = c.g.libc.get("nkeys", -1) + 1
    c.g.w32(out, n)
    c.g.libc.setdefault("dtors", {})[n] = dtor
    return 0


@api("pthread_key_delete", "i")
def key_delete(c, key):
    c.g.libc.get("dtors", {}).pop(key, None)  # destructors no longer run
    return 0


@api("pthread_setspecific", "ip")
def key_set(c, key, v):
    c.t.ctx.tls[key] = v
    return 0


@api("pthread_getspecific", "i", "p")
def key_get(c, key):
    return c.t.ctx.tls.get(key, 0)


@api("pthread_setcancelstate pthread_setcanceltype", "ip")
def cancel_state(c, v, old):
    if old:
        c.g.w32(old, 0)
    return 0


@api("pthread_testcancel", "", "v")
def testcancel(c):
    return 0
