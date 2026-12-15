"""Clocks, sleeping, timers and kernel timeouts, all in virtual time."""
from __future__ import annotations

import struct

from .. import kernel as K
from ..machine import api
from .ipc import SIGEV_UNBLOCK, event_channel, fire_event, read_event

NS = 1_000_000_000
EPOCH = 1_765_756_800 * NS  # fixed start of the virtual CLOCK_REALTIME
CLOCK_REALTIME, CLOCK_MONOTONIC = 0, 2
TIMER_ABSTIME = 0x80000000
TIMEOUT_STATES = {K.SEND: 4, K.RECEIVE: 5, K.REPLY: 6, K.SIGWAIT: 11, K.NANOSLEEP: 12,
                  K.MUTEX: 13, K.CONDVAR: 14, K.JOIN: 15, K.SEM: 17}


def clock(c, cid: int) -> int:
    t = max(c.t.vt, c.k.now) if c.k.ncpu == 1 else c.t.vt
    if cid == CLOCK_REALTIME:
        return EPOCH + t
    if cid == CLOCK_MONOTONIC:
        return t
    return c.t.cpu_ns


def rd_ts(g, p: int) -> int:
    s, n = struct.unpack("<qq", g.read(p, 16))
    return s * NS + n


def wr_ts(g, p: int, ns: int) -> None:
    g.write(p, struct.pack("<qq", ns // NS, ns % NS))


def arm_until(c, state: str, ts: int, cid: int = CLOCK_REALTIME) -> None:
    """Arm a timeout for a POSIX *timed* call that takes an absolute time."""
    c.t.armed_timeout = ({state}, max(rd_ts(c.g, ts) - clock(c, cid), 0))


# ----------------------------------------------------------------- clocks
@api("clock_gettime", "ip", style="errno")
def clock_gettime(c, cid, ts):
    wr_ts(c.g, ts, clock(c, cid))
    return 0


@api("clock_getres", "ip", style="errno")
def clock_getres(c, cid, ts):
    if ts:
        wr_ts(c.g, ts, 1)
    return 0


@api("ClockTime ClockTime_r", "ipp", style="errno")
def clock_time(c, cid, new, old):
    if old:
        c.g.w64(old, clock(c, cid))
    return K.Err(K.EPERM) if new else 0


@api("ClockCycles", "", "p")
def clock_cycles(c):
    return clock(c, CLOCK_MONOTONIC)


@api("time", "p", "l")
def time_(c, out):
    s = clock(c, CLOCK_REALTIME) // NS
    if out:
        c.g.w64(out, s)
    return s


@api("gettimeofday", "pp")
def gettimeofday(c, tv, tz):
    ns = clock(c, CLOCK_REALTIME)
    c.g.write(tv, struct.pack("<qi4x", ns // NS, ns % NS // 1000))
    return 0


@api("clock", "", "l")
def clock_fn(c):
    return c.t.cpu_ns // 1000


# --------------------------------------------------------------- sleeping
def _sleep(c, ns: int):
    r = yield c.k.sleep(c.t, ns)
    return r if isinstance(r, K.Err) and r else 0


@api("nanosleep", "pp", "i", True, "errno")
def nanosleep(c, req, rem):
    return _sleep(c, rd_ts(c.g, req))


@api("clock_nanosleep", "iupp", "i", True, "pos")
def clock_nanosleep(c, cid, flags, req, rem):
    ns = rd_ts(c.g, req)
    return _sleep(c, max(ns - clock(c, cid), 0) if flags & TIMER_ABSTIME else ns)


@api("usleep", "u", "i", True, "errno")
def usleep(c, us):
    return _sleep(c, us * 1000)


@api("sleep", "u", "i", True)
def sleep(c, s):
    return _sleep(c, s * NS)


@api("delay", "u", "i", True)
def delay(c, ms):
    return _sleep(c, ms * 1_000_000)


@api("nanospin_ns", "p")
def nanospin_ns(c, ns):
    c.k.advance(c.t, ns)
    return 0


# ----------------------------------------------------------------- timers
def _make(c, cid: int, evp: int):
    proc, m = c.t.proc, c.m
    if evp == 0:
        m.unsupported = f"{proc.name}: timer_create() without an event delivers a signal"
        return K.Err(K.ENOTSUP)
    e = read_event(c.g, evp)
    tm = c.k.timer_create(c.t, None, "", event_channel(proc, e))
    tm.label, tm.clock = f"{proc.name}:timer{tm.tid}", cid
    tm.fire = lambda: fire_event(m, proc, e, tm.label)
    return tm


@api("timer_create", "ipp", "i", True, "errno")
def timer_create(c, cid, ev, out):
    tm = _make(c, cid, ev)
    if isinstance(tm, K.Err):
        return tm
    c.g.w32(out, tm.tid)
    return 0


@api("TimerCreate TimerCreate_r", "ip", "i", True, "errno")
def timer_create_kernel(c, cid, ev):
    tm = _make(c, cid, ev)
    return tm if isinstance(tm, K.Err) else tm.tid


def _arm(c, tid, flags, first, interval):
    """Returns (result, previous (remaining, interval))."""
    tm = c.t.proc.timers.get(tid)
    if tm is None:
        return K.Err(K.EINVAL), None
    old = (max(tm.deadline - c.k.now, 0) if tm.deadline else 0, tm.interval)
    if first == 0:
        tm.deadline = tm.interval = 0
    else:
        if flags & TIMER_ABSTIME:
            first -= clock(c, tm.clock)
        tm.deadline, tm.interval = max(c.t.vt, c.k.now) + max(first, 1), interval
    c.k.log(c.t, "timer", f"{tm.label} armed: first {first} ns, interval {interval} ns",
            first=first, interval=interval)
    return 0, old


@api("timer_settime", "iupp", "i", True, "errno")
def timer_settime(c, tid, flags, new, old):
    # struct itimerspec { it_value, it_interval } (QNX order)
    r, prev = _arm(c, tid, flags, rd_ts(c.g, new), rd_ts(c.g, new + 16))
    if old and prev:
        wr_ts(c.g, old, prev[0])
        wr_ts(c.g, old + 16, prev[1])
    return r


@api("TimerSettime TimerSettime_r", "iupp", "i", True, "errno")
def timer_settime_kernel(c, tid, flags, new, old):
    r, prev = _arm(c, tid, flags, c.g.u64(new), c.g.u64(new + 8))
    if old and prev:
        c.g.write(old, struct.pack("<QQ", *prev))
    return r


@api("timer_delete TimerDestroy TimerDestroy_r", "i", "i", True, "errno")
def timer_delete(c, tid):
    return c.k.timer_delete(c.t, tid)


@api("timer_getoverrun", "i", style="errno")
def timer_getoverrun(c, tid):
    tm = c.t.proc.timers.get(tid)
    return tm.overruns if tm else K.Err(K.EINVAL)


def _timeout(c, cid, flags, notify, ns):
    if notify and read_event(c.g, notify).kind not in (SIGEV_UNBLOCK, 0):
        c.m.unsupported = "TimerTimeout() is modelled only with SIGEV_UNBLOCK"
        return 0
    if flags & TIMER_ABSTIME:
        ns = max(ns - clock(c, cid), 0)
    states = {s for s, bit in TIMEOUT_STATES.items() if flags >> bit & 1}
    c.t.armed_timeout = (states, ns) if states else None
    return 0


@api("TimerTimeout TimerTimeout_r", "iuppp", style="errno")
def timer_timeout_kernel(c, cid, flags, notify, ntime, otime):
    return _timeout(c, cid, flags, notify, c.g.u64(ntime) if ntime else 0)


@api("timer_timeout", "iuppp", style="errno")
def timer_timeout(c, cid, flags, notify, ntime, otime):
    return _timeout(c, cid, flags, notify, rd_ts(c.g, ntime) if ntime else 0)
