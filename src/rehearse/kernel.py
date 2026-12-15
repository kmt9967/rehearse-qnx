"""A deterministic model of the parts of the QNX 8.0 microkernel that decide
*who runs next and who is waiting for whom*.

Nothing in here knows about CPUs, memory or ELF files.  Threads are opaque
objects; every kernel call either finishes immediately or returns ``BLOCKED``
and completes later through :meth:`Kernel._wake`.  That makes the model small
enough to be checked against an independent oracle (see ``tests/oracle.py``).

Each rule is taken from the public QNX SDP 8.0 documentation; the section is
named next to the code that implements it ("Doc:").
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional


# --- QNX errno values (target values, not the host's) -----------------------
EOK, EPERM, ENOENT, ESRCH, EINTR = 0, 1, 2, 3, 4
EBADF, EAGAIN, ENOMEM, EFAULT, EBUSY, EEXIST = 9, 11, 12, 14, 16, 17
EINVAL, EMFILE = 22, 24
EDEADLK, ENOSYS, ETIMEDOUT, EMSGSIZE = 45, 89, 260, 240
ENXIO, ERESTART, ENOTSUP, ECHILD, EACCES = 6, 91, 48, 10, 13
EOWNERDEAD = 58

# --- Thread states, spelled the way pidin prints them -----------------------
RUNNING, READY, DEAD = "RUNNING", "READY", "DEAD"
SEND, RECEIVE, REPLY = "SEND", "RECEIVE", "REPLY"
MUTEX, CONDVAR, SEM, JOIN = "MUTEX", "CONDVAR", "SEM", "JOIN"
NANOSLEEP, BARRIER, RWLOCK, SIGWAIT = "NANOSLEEP", "BARRIER", "RWLOCK", "SIGWAITINFO"
WAITPID = "WAITPID"

# --- Flags ------------------------------------------------------------------
CHF_FIXED_PRIORITY = 0x0001
CHF_UNBLOCK = 0x0002
CHF_THREAD_DEATH = 0x0004
CHF_DISCONNECT = 0x0008
CHF_COID_DISCONNECT = 0x0040
CHF_PRIVATE = 0x1000
SIDE_CHANNEL = 0x40000000
PULSE_UNBLOCK, PULSE_DISCONNECT = -32, -33
PULSE_THREADDEATH, PULSE_COIDDEATH = -34, -35

SCHED_FIFO, SCHED_RR, SCHED_OTHER = 1, 2, 3


class _Blocked:
    def __repr__(self) -> str:
        return "BLOCKED"


BLOCKED = _Blocked()


class Err(int):
    """An errno result, distinguishable from an ordinary integer."""

    def __repr__(self) -> str:
        return f"Err({int(self)})"


@dataclass
class Pulse:
    code: int
    value: int
    prio: int
    scoid: int = 0
    seq: int = 0
    origin: str = ""


@dataclass
class Message:
    """One MsgSend in flight.  ``payload`` is opaque to the kernel model."""

    client: "Thread"
    coid: int
    channel: "Channel"
    payload: Any
    nbytes: int
    reply_cap: int
    seq: int
    rcvid: int = 0
    received_by: Optional["Thread"] = None
    scoid: int = 0
    unblock_error: int = 0
    unblock_sent: bool = False


@dataclass
class Connection:
    coid: int
    proc: "Process"
    channel: Optional["Channel"]
    chid: int
    scoid: int = 0
    flags: int = 0
    links: int = 1


class Channel:
    def __init__(self, chid: int, proc: "Process", flags: int):
        self.chid, self.proc, self.flags = chid, proc, flags
        self.name: str = ""
        self.receivers: list[Thread] = []  # Doc: "Receive: a LIFO queue"
        self.sendq: list[Message] = []  # Doc: "Send: a priority FIFO queue"
        self.pulses: list[Pulse] = []
        self.replyq: dict[int, Message] = {}
        self.served_by: set[Thread] = set()  # threads boosted by "server boost"
        self.connections: list[Connection] = []
        self.destroyed = False

    @property
    def label(self) -> str:
        who = f"{self.proc.name}:ch{self.chid}"
        return f"{who} ({self.name})" if self.name else who


@dataclass
class Mutex:
    key: Any
    label: str
    protocol: str = "inherit"  # inherit | none | protect
    kind: str = "errorcheck"  # errorcheck | recursive | normal
    ceiling: int = 0
    robust: bool = False
    owner_died: bool = False
    owner: Optional["Thread"] = None
    count: int = 0
    waiters: list["Thread"] = field(default_factory=list)


@dataclass
class Condvar:
    key: Any
    label: str
    waiters: list["Thread"] = field(default_factory=list)
    clock: int = 0


@dataclass
class Semaphore:
    key: Any
    label: str
    value: int = 0
    waiters: list["Thread"] = field(default_factory=list)
    holders: list["Thread"] = field(default_factory=list)  # heuristic, see analysis


@dataclass
class Barrier:
    key: Any
    label: str
    need: int = 1
    waiters: list["Thread"] = field(default_factory=list)


@dataclass
class RwLock:
    key: Any
    label: str
    writer: Optional["Thread"] = None
    readers: list["Thread"] = field(default_factory=list)
    waiters: list[tuple["Thread", str]] = field(default_factory=list)


@dataclass
class Timer:
    tid: int
    proc: "Process"
    deadline: int = 0  # 0 = disarmed
    interval: int = 0
    fire: Optional[Callable[[], None]] = None
    label: str = ""
    channel: Optional[Channel] = None
    overruns: int = 0
    clock: int = 2


class Thread:
    def __init__(self, proc: "Process", tid: int, prio: int, policy: int = SCHED_RR):
        self.proc, self.tid = proc, tid
        self.name = ""
        self.base_prio = prio  # set by pthread_setschedparam and friends
        self.msg_prio: Optional[int] = None  # inherited through a channel
        self.eff_prio = prio
        self.policy = policy
        self.state = READY
        self.wait: Any = None  # object we are blocked on
        self.wait_since = 0
        self.ready_seq = 0
        self.vt = 0  # thread-local virtual time (ns)
        self.held: list[Mutex] = []
        self.detached = False
        self.joiner: Optional[Thread] = None
        self.exit_value: Any = None
        self.wake_value: Any = None
        self.timeout: Optional[Timer] = None
        self.armed_timeout: Optional[tuple[set[str], int]] = None
        self._timeout_plan: Optional[tuple[set[str], int]] = None
        self.cpu_ns = 0
        self.ctx: Any = None  # owned by the machine
        self.reaped = False
        self.yielded = False
        self.relock = False  # woken from a condition variable, needs its mutex

    @property
    def label(self) -> str:
        n = self.name or f"t{self.tid}"
        return f"{self.proc.name}/{n}"

    @property
    def alive(self) -> bool:
        return self.state != DEAD

    @property
    def runnable(self) -> bool:
        return self.state in (READY, RUNNING)

    def __repr__(self) -> str:
        return f"<{self.label} {self.state} p{self.eff_prio}>"


class Process:
    def __init__(self, pid: int, name: str):
        self.pid, self.name = pid, name
        self.threads: list[Thread] = []
        self.channels: dict[int, Channel] = {}
        self.connections: dict[int, Connection] = {}
        self.timers: dict[int, Timer] = {}
        self.sync: dict[tuple[str, Any], Any] = {}
        self.exited = False
        self.exit_code: Optional[int] = None
        self.ctx: Any = None
        self._next_tid = 1
        self._next_chid = 1
        self._next_timer = 1

    def live_threads(self) -> list[Thread]:
        return [t for t in self.threads if t.alive]


@dataclass
class Event:
    t: int
    thread: str
    kind: str
    text: str
    data: dict


class Kernel:
    """The whole simulated machine, minus instruction execution."""

    def __init__(self, ncpu: int = 1, trace: bool = True):
        if ncpu < 1:
            raise ValueError("ncpu must be at least 1")
        self.ncpu = ncpu
        self.now = 0
        self.processes: dict[int, Process] = {}
        self.names: dict[str, Channel] = {}
        self.events: list[Event] = []
        self.findings: list[dict] = []
        self.trace = trace
        self._seq = 0
        self._next_pid = 4099
        self._rcvid = 0x10000
        self._timers: list[Timer] = []
        self.current: Optional[Thread] = None
        self.inversions: dict[tuple[str, str, str], dict] = {}
        self.clients: dict[int, Process] = {}  # every rcvid ever handed out

    # ------------------------------------------------------------------ util
    def seq(self) -> int:
        self._seq += 1
        return self._seq

    def log(self, thread: Optional[Thread], kind: str, text: str, **data: Any) -> None:
        if self.trace:
            if thread:
                data["key"] = f"{thread.proc.pid}.{thread.tid}"
            self.events.append(
                Event(self.now, thread.label if thread else "kernel", kind, text, data))

    def finding(self, rule: str, severity: str, thread: Optional[Thread], text: str, **data) -> None:
        key = (rule, thread.label if thread else "", data.get("site", text))
        for f in self.findings:
            if f["key"] == key:
                f["count"] += 1
                return
        self.findings.append(dict(key=key, rule=rule, severity=severity, time=self.now,
                                  thread=thread.label if thread else "", text=text,
                                  count=1, data=data))
        self.log(thread, "finding", text, rule=rule, severity=severity)

    # ------------------------------------------------- processes and threads
    def spawn(self, name: str, prio: int = 10, policy: int = SCHED_RR) -> Process:
        base, n = name, 2
        while any(p.name == name for p in self.processes.values()):
            name, n = f"{base}#{n}", n + 1
        proc = Process(self._next_pid, name)
        self._next_pid += 4096 + 1
        self.processes[proc.pid] = proc
        self.thread_create(None, proc, prio, policy)
        return proc

    def thread_create(self, creator: Optional[Thread], proc: Process, prio: int,
                      policy: int = SCHED_RR, name: str = "") -> Thread:
        t = Thread(proc, proc._next_tid, prio, policy)
        self._name(t, name)
        proc._next_tid += 1
        proc.threads.append(t)
        t.vt = creator.vt if creator else self.now
        t.ready_seq = self.seq()
        self.log(creator or t, "create", f"created {t.label} at priority {prio}",
                 child=t.label, prio=prio)
        return t

    def _name(self, t: Thread, name: str) -> None:
        base, n = name or f"t{t.tid}", 2
        name = base
        while any(x is not t and x.name == name for x in t.proc.threads):
            name, n = f"{base}#{n}", n + 1
        t.name = name

    def rename(self, t: Thread, name: str) -> None:
        old = t.label
        self._name(t, name)
        self.log(t, "rename", f"{old} is now {t.label}", old=old, new=t.label)

    def thread_exit(self, t: Thread, value: Any = None) -> None:
        if not t.alive:
            return
        for m in list(t.held):
            if m.robust:
                m.count, m.owner_died = 1, True
                self.mutex_unlock(t, m)
            else:
                self.finding("mutex-owner-died", "warning", t,
                             f"{t.label} exited while holding mutex {m.label}", site=m.label)
        self._detach_thread(t)
        t.exit_value = value
        t.state, t.wait = DEAD, None
        self.log(t, "exit", f"{t.label} exited")
        if t.joiner is not None:
            j, t.joiner = t.joiner, None
            t.reaped = True
            self._wake(j, (EOK, value))
        for ch in t.proc.channels.values():
            if ch.flags & CHF_THREAD_DEATH:
                self._queue_pulse(ch, Pulse(PULSE_THREADDEATH, t.tid, t.eff_prio, origin="kernel"))
        if not t.proc.live_threads():
            self.process_exit(t.proc, 0)

    def _detach_thread(self, t: Thread) -> None:
        """Remove a dying or unblocked thread from whatever queue it sits in."""
        w = t.wait
        if t.state == SEND and isinstance(w, Message) and w in w.channel.sendq:
            w.channel.sendq.remove(w)
        elif t.state == REPLY and isinstance(w, Message):
            w.channel.replyq.pop(w.rcvid, None)
        elif t.state == RECEIVE and isinstance(w, Channel) and t in w.receivers:
            w.receivers.remove(t)
        elif t.state in (MUTEX, CONDVAR, SEM, BARRIER) and w is not None and t in w.waiters:
            w.waiters.remove(t)
            if t.state == MUTEX:
                self._recompute(w.owner)
        elif t.state == RWLOCK and w is not None:
            w.waiters = [(x, k) for x, k in w.waiters if x is not t]
        elif t.state == JOIN and w is not None:
            w.joiner = None
        for p in self.processes.values():
            for ch in p.channels.values():
                ch.served_by.discard(t)
        self._cancel_timeout(t)

    def process_exit(self, proc: Process, code: int) -> None:
        if proc.exited:
            return
        proc.exited, proc.exit_code = True, code
        self.log(proc.threads[0], "process-exit", f"{proc.name} exited with status {code}",
                 code=code)
        for ch in proc.channels.values():
            for m in ch.replyq.values():
                self.finding("reply-never-sent", "error", m.received_by,
                             f"{proc.name} exited while {m.client.label} was still REPLY-blocked "
                             f"on it; the client's MsgSend fails with ESRCH",
                             site=f"{ch.label}<-{m.client.label}")
        for t in proc.threads:
            if t.alive:
                self._detach_thread(t)
                t.state, t.wait = DEAD, None
        for ch in list(proc.channels.values()):
            self._destroy_channel(ch)
        for c in list(proc.connections.values()):
            self._drop_connection(c)
        for tm in proc.timers.values():
            tm.deadline = 0
        for p in self.processes.values():
            for t in p.threads:
                if t.state == WAITPID and t.wait in (proc, None):
                    self._wake(t, proc)

    # --------------------------------------------------------- blocking/waking
    def _block(self, t: Thread, state: str, on: Any) -> _Blocked:
        t.state, t.wait, t.wait_since = state, on, self.now
        if t.armed_timeout is not None:
            states, ns = t.armed_timeout
            t.armed_timeout = None
            t._timeout_plan = (states, self.now + ns)
            if state in states:
                self._start_timeout(t, self.now + ns, ETIMEDOUT)
        self.log(t, "block", f"{state}-blocked", state=state, on=self.describe_wait(t))
        return BLOCKED

    def _wake(self, t: Thread, value: Any, vt: Optional[int] = None) -> None:
        if t.state == DEAD:
            return
        self._cancel_timeout(t)
        t._timeout_plan = None
        was = t.state
        t.relock = was == CONDVAR
        t.state, t.wait, t.wake_value = READY, None, value
        t.ready_seq = self.seq()
        src = vt if vt is not None else (self.current.vt if self.current else self.now)
        t.vt = max(t.vt, src)
        self.log(t, "ready", f"unblocked from {was}", was=was)

    def _start_timeout(self, t: Thread, deadline: int, err: int) -> None:
        tm = Timer(-1, t.proc, max(deadline, 1), label=f"timeout({t.label})")
        tm.fire = lambda: self.unblock(t, err)
        t.timeout = tm
        self._timers.append(tm)

    def _cancel_timeout(self, t: Thread) -> None:
        if t.timeout is not None:
            t.timeout.deadline = 0
            if t.timeout in self._timers:
                self._timers.remove(t.timeout)
            t.timeout = None

    def unblock(self, t: Thread, err: int) -> bool:
        """A timeout or signal wants ``t`` out of its blocked state.

        Doc (ChannelCreate, _NTO_CHF_UNBLOCK): a REPLY-blocked client on such a
        channel stays blocked; the server gets a _PULSE_CODE_UNBLOCK instead.
        """
        if t.state == REPLY:
            m: Message = t.wait
            if m.channel.flags & CHF_UNBLOCK and not m.channel.destroyed:
                t.timeout = None
                if not m.unblock_sent:
                    m.unblock_sent, m.unblock_error = True, err
                    self._queue_pulse(m.channel, Pulse(PULSE_UNBLOCK, m.rcvid, t.eff_prio,
                                                       m.scoid, origin=t.label))
                return False
        if t.state in (READY, RUNNING, DEAD):
            return False
        if t.state == CONDVAR:
            cv = t.wait
            cv.waiters.remove(t)
        else:
            self._detach_thread(t)
        self._wake(t, Err(err), vt=self.now)
        return True

    # --------------------------------------------------------------- priority
    def _recompute(self, t: Optional[Thread]) -> None:
        """Effective priority = own (or message-inherited) priority, raised by
        waiters on mutexes the thread owns.  Doc: "Mutexes", "directly or
        indirectly", so the change is propagated along the chain of owners.
        """
        guard = 0
        while t is not None and t.alive:
            p = t.msg_prio if t.msg_prio is not None else t.base_prio
            for m in t.held:
                if m.protocol == "inherit":
                    for w in m.waiters:
                        p = max(p, w.eff_prio)
                elif m.protocol == "protect":
                    p = max(p, m.ceiling)
            if p == t.eff_prio:
                return
            old, t.eff_prio = t.eff_prio, p
            self.log(t, "priority", f"priority {old} -> {p}", old=old, new=p)
            if t.state == MUTEX:
                t = t.wait.owner
            else:
                if t.state == SEND:
                    self._sort_sendq(t.wait.channel)
                    self._server_boost(t.wait.channel, p, t.label)
                return
            guard += 1
            if guard > 10_000:
                return

    def set_priority(self, t: Thread, prio: int, policy: Optional[int] = None) -> None:
        # Doc: an explicit pthread_setschedparam() ends message inheritance.
        t.base_prio, t.msg_prio = prio, None
        if policy is not None:
            t.policy = policy
        self._recompute(t)

    def _inherit(self, t: Thread, ch: Channel, prio: int, source: str) -> None:
        if ch.flags & CHF_FIXED_PRIORITY:
            return
        if t.msg_prio != prio:
            t.msg_prio = prio
            before = t.eff_prio
            self._recompute(t)
            if before != t.eff_prio:
                self.log(t, "inherit", f"inherits priority {t.eff_prio} from {source}",
                         source=source, prio=t.eff_prio)

    def _server_boost(self, ch: Channel, prio: int, source: str) -> None:
        """Doc (ChannelCreate): if no thread is waiting to receive, boost every
        thread of the process that has received from this channel before."""
        if ch.flags & CHF_FIXED_PRIORITY:
            return
        for s in ch.proc.threads:
            if s.alive and s in ch.served_by and s.eff_prio < prio:
                self._inherit(s, ch, prio, source)

    # --------------------------------------------------- channels/connections
    def channel_create(self, t: Thread, flags: int = 0) -> int:
        p = t.proc
        chid = p._next_chid
        p._next_chid += 1
        p.channels[chid] = Channel(chid, p, flags)
        self.log(t, "channel", f"ChannelCreate -> {chid}", chid=chid)
        return chid

    def channel_destroy(self, t: Thread, chid: int) -> int | Err:
        ch = t.proc.channels.get(chid)
        if ch is None:
            return Err(EINVAL)
        self._destroy_channel(ch)
        return EOK

    def _destroy_channel(self, ch: Channel) -> None:
        ch.destroyed = True
        ch.proc.channels.pop(ch.chid, None)
        for n in [n for n, c in self.names.items() if c is ch]:
            del self.names[n]
        for m in list(ch.sendq) + list(ch.replyq.values()):
            self._wake(m.client, Err(ESRCH))
        ch.sendq.clear()
        ch.replyq.clear()
        for r in list(ch.receivers):
            self._wake(r, Err(ESRCH))
        ch.receivers.clear()
        for c in ch.connections:
            c.channel = None
            for other in list(c.proc.channels.values()):
                if other.flags & CHF_COID_DISCONNECT and not c.proc.exited:
                    self._queue_pulse(other, Pulse(PULSE_COIDDEATH, c.coid, 10, origin="kernel"))
        ch.connections.clear()

    def connect_attach(self, t: Thread, pid: int, chid: int, index: int = 0,
                       flags: int = 0) -> int | Err:
        proc = t.proc if pid == 0 else self.processes.get(pid)
        if proc is None or proc.exited:
            return Err(ESRCH)
        ch = proc.channels.get(chid)
        if ch is None:
            return Err(ESRCH)
        if ch.flags & CHF_PRIVATE and proc is not t.proc:
            return Err(EPERM)
        coid = SIDE_CHANNEL if index & SIDE_CHANNEL else max(index, 0)
        used = t.proc.connections
        while coid in used or (not index & SIDE_CHANNEL and coid < 3):
            coid += 1
        existing = [c for c in ch.connections if c.proc is t.proc]
        scoid = existing[0].scoid if existing else (SIDE_CHANNEL | self.seq())
        c = Connection(coid, t.proc, ch, chid, scoid, flags)
        used[coid] = c
        ch.connections.append(c)
        self.log(t, "connect", f"ConnectAttach -> coid {coid} on {ch.label}", coid=coid)
        return coid

    def connect_detach(self, t: Thread, coid: int) -> int | Err:
        c = t.proc.connections.get(coid)
        if c is None:
            return Err(EINVAL)
        for other in t.proc.threads:
            if other.state == SEND and other.wait.coid == coid:
                self._detach_thread(other)
                self._wake(other, Err(EBADF))
            elif other.state == REPLY and other.wait.coid == coid:
                self.unblock(other, EBADF)
        self._drop_connection(c)
        return EOK

    def _drop_connection(self, c: Connection) -> None:
        c.proc.connections.pop(c.coid, None)
        ch = c.channel
        if ch is None or ch.destroyed:
            return
        ch.connections.remove(c)
        if ch.flags & CHF_DISCONNECT and not any(o.proc is c.proc for o in ch.connections):
            self._queue_pulse(ch, Pulse(PULSE_DISCONNECT, 0, 10, c.scoid, origin="kernel"))

    # -------------------------------------------------------------- messages
    def _sort_sendq(self, ch: Channel) -> None:
        ch.sendq.sort(key=lambda m: (-m.client.eff_prio, m.seq))

    def msg_send(self, t: Thread, coid: int, payload: Any, nbytes: int, reply_cap: int):
        """Returns BLOCKED, or Err for an immediately failing send."""
        c = t.proc.connections.get(coid)
        if c is None or c.channel is None:
            self.finding("send-bad-coid", "warning", t,
                         f"MsgSend on coid {coid}, which is not connected to a channel (EBADF)",
                         site=f"coid{coid}")
            return Err(EBADF)
        ch = c.channel
        m = Message(t, coid, ch, payload, nbytes, reply_cap, self.seq(), scoid=c.scoid)
        self.log(t, "send", f"MsgSend {nbytes} bytes to {ch.label}", channel=ch.label,
                 server=ch.proc.name, seq=m.seq, bytes=nbytes)
        if ch.receivers:
            r = ch.receivers.pop()  # LIFO
            self._deliver(ch, r, m)
            return self._block(t, REPLY, m)
        ch.sendq.append(m)
        self._sort_sendq(ch)
        res = self._block(t, SEND, m)
        self._server_boost(ch, t.eff_prio, t.label)
        return res

    def _deliver(self, ch: Channel, r: Thread, m: Message, direct: bool = False):
        self._rcvid += 1
        m.rcvid, m.received_by = self._rcvid, r
        ch.replyq[m.rcvid] = m
        self.clients[m.rcvid] = m.client.proc
        ch.served_by.add(r)
        c = m.client
        if c.state == SEND and c._timeout_plan:
            # Doc (TimerTimeout): one timeout covers each listed blocking state
            states, deadline = c._timeout_plan
            if REPLY not in states:
                self._cancel_timeout(c)
            elif c.timeout is None:
                self._start_timeout(c, deadline, ETIMEDOUT)
        c.state = REPLY
        self._inherit(r, ch, m.client.eff_prio, m.client.label)
        self.log(r, "receive", f"received message from {m.client.label}", rcvid=m.rcvid,
                 client=m.client.label, seq=m.seq, channel=ch.label)
        if not direct:
            self._wake(r, m)
        return m

    def msg_receive(self, t: Thread, chid: int, pulses_only: bool = False):
        """Returns a Message, a Pulse, BLOCKED or Err."""
        ch = t.proc.channels.get(chid)
        if ch is None:
            return Err(ESRCH)
        best_m = ch.sendq[0] if ch.sendq and not pulses_only else None
        best_p = ch.pulses[0] if ch.pulses else None
        # Doc: "receives messages and pulses in priority order"
        if best_m and best_p:
            if (-best_p.prio, best_p.seq) <= (-best_m.client.eff_prio, best_m.seq):
                best_m = None
            else:
                best_p = None
        if best_p:
            ch.pulses.pop(0)
            ch.served_by.add(t)
            self._inherit(t, ch, best_p.prio, "pulse")
            self.log(t, "pulse-recv", f"received pulse code {best_p.code} value {best_p.value}",
                     code=best_p.code, seq=best_p.seq)
            return best_p
        if best_m:
            ch.sendq.pop(0)
            return self._deliver(ch, t, best_m, direct=True)
        ch.receivers.append(t)
        return self._block(t, RECEIVE, ch)

    def find_rcvid(self, t: Thread, rcvid: int) -> Optional[Message]:
        for ch in t.proc.channels.values():
            m = ch.replyq.get(rcvid)
            if m:
                return m
        return None

    def msg_reply(self, t: Thread, rcvid: int, status: int, payload: Any, nbytes: int,
                  error: Optional[int] = None) -> int | Err:
        if rcvid == 0:
            self.finding("reply-to-pulse", "error", t,
                         "MsgReply with rcvid 0: that was a pulse, which must not be replied to",
                         site="rcvid0")
            return Err(ESRCH)
        m = self.find_rcvid(t, rcvid)
        if m is None:
            self.finding("double-reply", "error", t,
                         "MsgReply to a client that is no longer REPLY-blocked "
                         "(already replied to, or it timed out): ESRCH", site="stale")
            return Err(ESRCH)
        del m.channel.replyq[rcvid]
        if error is None and nbytes > m.reply_cap:
            self.finding("reply-truncated", "warning", t,
                         f"reply of {nbytes} bytes truncated to the client's "
                         f"{m.reply_cap}-byte buffer", site=m.client.label)
        self.log(t, "reply", f"replied to {m.client.label}", client=m.client.label, seq=m.seq)
        if error is not None:
            err = m.unblock_error if error == -1 else error
            self._wake(m.client, Err(err) if err else (0, None, 0))
        else:
            self._wake(m.client, (status, payload, min(nbytes, m.reply_cap)))
        return EOK

    # ---------------------------------------------------------------- pulses
    def pulse_send(self, t: Thread, coid: int, prio: int, code: int, value: int) -> int | Err:
        if coid < 0:  # Doc (MsgSendPulse): channel -coid of the calling process
            ch, scoid = t.proc.channels.get(-coid), 0
        else:
            c = t.proc.connections.get(coid)
            ch, scoid = (c.channel, c.scoid) if c else (None, 0)
        if ch is None:
            return Err(EBADF)
        prio = t.eff_prio if prio == -1 else (prio or 1)  # Doc: "0 ... is changed to 1"
        if not 0 < prio <= 255:
            return Err(EINVAL)
        self.log(t, "pulse-send", f"MsgSendPulse code {code} to {ch.label}",
                 channel=ch.label, server=ch.proc.name, code=code)
        self._queue_pulse(ch, Pulse(code, value, prio, scoid, origin=t.label))
        return EOK

    def _queue_pulse(self, ch: Channel, p: Pulse) -> None:
        if ch.destroyed:
            return
        p.seq = self.seq()
        cur = self.current
        sender = f"{cur.proc.pid}.{cur.tid}" if cur and cur.label == p.origin else ""
        self.log(None, "pulse", f"pulse code {p.code} from {p.origin or 'kernel'} "
                 f"queued on {ch.label}", seq=p.seq, sender=sender)
        if ch.receivers:
            r = ch.receivers.pop()
            ch.served_by.add(r)
            self._inherit(r, ch, p.prio, "pulse")
            self.log(r, "pulse-recv", f"received pulse code {p.code} value {p.value}",
                     code=p.code, seq=p.seq, origin=p.origin)
            self._wake(r, p)
            return
        ch.pulses.append(p)
        ch.pulses.sort(key=lambda q: (-q.prio, q.seq))
        self._server_boost(ch, p.prio, "pulse")

    # ----------------------------------------------------------- name service
    def name_attach(self, t: Thread, name: str, flags: int = 0) -> int | Err:
        if not name or name.startswith("/") or ".." in name:
            return Err(EINVAL)
        if name in self.names:
            return Err(EEXIST)
        # Doc (name_attach): channel has COID_DISCONNECT | UNBLOCK | DISCONNECT set
        chid = self.channel_create(t, CHF_COID_DISCONNECT | CHF_UNBLOCK | CHF_DISCONNECT | flags)
        ch = t.proc.channels[chid]
        ch.name = name
        self.names[name] = ch
        return chid

    def name_open(self, t: Thread, name: str) -> int | Err:
        ch = self.names.get(name)
        if ch is None:
            return Err(ENOENT)
        return self.connect_attach(t, ch.proc.pid, ch.chid, SIDE_CHANNEL)

    # ----------------------------------------------------------------- mutex
    def mutex_lock(self, t: Thread, m: Mutex):
        if m.owner is None:
            self._take(t, m)
            if m.owner_died:
                m.owner_died = False
                return Err(EOWNERDEAD)
            return EOK
        if m.owner is t:
            if m.kind == "recursive":
                m.count += 1
                return EOK
            if m.kind == "errorcheck":
                self.finding("mutex-relock", "error", t,
                             f"locked mutex {m.label} twice; pthread_mutex_lock returns EDEADLK",
                             site=m.label)
                return Err(EDEADLK)
        m.waiters.append(t)
        res = self._block(t, MUTEX, m)
        self._recompute(m.owner)
        return res

    def mutex_trylock(self, t: Thread, m: Mutex):
        if m.owner is None:
            self._take(t, m)
            return EOK
        if m.owner is t and m.kind == "recursive":
            m.count += 1
            return EOK
        return Err(EBUSY)

    def _take(self, t: Thread, m: Mutex) -> None:
        m.owner, m.count = t, 1
        t.held.append(m)
        self.log(t, "lock", f"locked {m.label}", mutex=m.label)
        self._recompute(t)

    def mutex_unlock(self, t: Thread, m: Mutex):
        if m.owner is not t:
            self.finding("mutex-not-owner", "error", t,
                         f"unlocked mutex {m.label}, owned by "
                         f"{m.owner.label if m.owner else 'nobody'} (EPERM)", site=m.label)
            return Err(EPERM)
        m.count -= 1
        if m.count:
            return EOK
        t.held.remove(m)
        m.owner = None
        self.log(t, "unlock", f"unlocked {m.label}", mutex=m.label)
        if m.waiters:
            # Doc: "the highest-priority thread waiting ... will unblock and
            # become the new owner"
            w = max(m.waiters, key=lambda x: (x.eff_prio, -m.waiters.index(x)))
            m.waiters.remove(w)
            self._wake(w, Err(EOWNERDEAD) if m.owner_died else EOK)
            m.owner_died = False
            self._take(w, m)
        self._recompute(t)
        return EOK

    # --------------------------------------------------------------- condvar
    def cond_wait(self, t: Thread, cv: Condvar, m: Mutex):
        if m.owner is not t:
            self.finding("condwait-without-mutex", "error", t,
                         f"pthread_cond_wait on {cv.label} without owning {m.label}",
                         site=cv.label)
            return Err(EPERM)
        self.mutex_unlock(t, m)
        cv.waiters.append(t)
        return self._block(t, CONDVAR, cv)

    def cond_signal(self, t: Thread, cv: Condvar, broadcast: bool = False) -> int:
        self.log(t, "signal", f"{'broadcast' if broadcast else 'signal'} {cv.label}",
                 waiters=len(cv.waiters))
        while cv.waiters:
            w = max(cv.waiters, key=lambda x: (x.eff_prio, -cv.waiters.index(x)))
            cv.waiters.remove(w)
            self._wake(w, EOK)
            if not broadcast:
                break
        return EOK

    # ------------------------------------------------------------- semaphore
    def sem_wait(self, t: Thread, s: Semaphore):
        if s.value > 0:
            s.value -= 1
            s.holders.append(t)
            return EOK
        s.waiters.append(t)
        return self._block(t, SEM, s)

    def sem_trywait(self, t: Thread, s: Semaphore):
        if s.value > 0:
            s.value -= 1
            s.holders.append(t)
            return EOK
        return Err(EAGAIN)

    def sem_post(self, t: Thread, s: Semaphore) -> int:
        if t in s.holders:
            s.holders.remove(t)
        elif s.holders:
            s.holders.pop(0)
        if s.waiters:
            w = max(s.waiters, key=lambda x: (x.eff_prio, -s.waiters.index(x)))
            s.waiters.remove(w)
            s.holders.append(w)
            self._wake(w, EOK)
        else:
            s.value += 1
        return EOK

    # --------------------------------------------------- barrier/rwlock/join
    def barrier_wait(self, t: Thread, b: Barrier):
        if len(b.waiters) + 1 >= b.need:
            for w in b.waiters:
                self._wake(w, 0)
            b.waiters = []
            return -1  # PTHREAD_BARRIER_SERIAL_THREAD
        b.waiters.append(t)
        return self._block(t, BARRIER, b)

    def rw_lock(self, t: Thread, rw: RwLock, kind: str, block: bool = True):
        if rw.writer is t:
            return Err(EDEADLK)
        free = rw.writer is None and not rw.readers
        if (kind == "w" and free) or (kind == "r" and rw.writer is None and not any(
                k == "w" for _, k in rw.waiters)):
            if kind == "w":
                rw.writer = t
            else:
                rw.readers.append(t)
            return EOK
        if not block:
            return Err(EBUSY)
        rw.waiters.append((t, kind))
        return self._block(t, RWLOCK, rw)

    def rw_unlock(self, t: Thread, rw: RwLock):
        if rw.writer is t:
            rw.writer = None
        elif t in rw.readers:
            rw.readers.remove(t)
        else:
            return Err(EPERM)
        while rw.waiters and rw.writer is None:
            w, k = rw.waiters[0]
            if k == "w":
                if rw.readers:
                    break
                rw.writer = w
            else:
                rw.readers.append(w)
            rw.waiters.pop(0)
            self._wake(w, EOK)
            if k == "w":
                break
        return EOK

    def join(self, t: Thread, tid: int):
        target = next((x for x in t.proc.threads if x.tid == tid), None)
        if target is None or target.reaped or target.detached:
            return Err(ESRCH if target is None or target.reaped else EINVAL)
        if target is t:
            return Err(EDEADLK)
        if not target.alive:
            target.reaped = True
            return (EOK, target.exit_value)
        if target.joiner is not None:
            return Err(EBUSY)
        target.joiner = t
        return self._block(t, JOIN, target)

    def waitpid(self, t: Thread, pid: int):
        if pid > 0:
            p = self.processes.get(pid)
            if p is None:
                return Err(ECHILD)
            if p.exited:
                return p
            return self._block(t, WAITPID, p)
        done = [p for p in self.processes.values() if p.exited and p is not t.proc]
        return done[0] if done else self._block(t, WAITPID, None)

    # ------------------------------------------------------------------ time
    def sleep(self, t: Thread, ns: int):
        self._block(t, NANOSLEEP, None)
        self._start_timeout(t, max(self.now, t.vt) + max(ns, 1), EOK)
        return BLOCKED

    def timer_create(self, t: Thread, fire: Callable[[], None], label: str,
                     channel: Optional[Channel] = None) -> Timer:
        p = t.proc
        tm = Timer(p._next_timer, p, fire=fire, label=label, channel=channel)
        p._next_timer += 1
        p.timers[tm.tid] = tm
        self._timers.append(tm)
        return tm

    def timer_delete(self, t: Thread, tid: int) -> int | Err:
        tm = t.proc.timers.pop(tid, None)
        if tm is None:
            return Err(EINVAL)
        tm.deadline = 0
        self._timers.remove(tm)
        return EOK

    def next_deadline(self) -> Optional[int]:
        return min((x.deadline for x in self._timers if x.deadline), default=None)

    def fire_due(self) -> bool:
        fired = False
        while True:
            due = [x for x in self._timers if x.deadline and x.deadline <= self.now]
            if not due:
                return fired
            tm = min(due, key=lambda x: x.deadline)
            prev, self.current = self.current, None
            if tm.interval:
                tm.deadline += tm.interval
                if tm.deadline <= self.now:
                    missed = (self.now - tm.deadline) // tm.interval + 1
                    tm.overruns += missed
                    tm.deadline += missed * tm.interval
            else:
                tm.deadline = 0
                if tm.tid == -1 and tm in self._timers:
                    self._timers.remove(tm)
            if tm.fire:
                tm.fire()
            self.current = prev
            fired = True

    def advance(self, t: Thread, ns: int) -> None:
        """Thread ``t`` just consumed ``ns`` of CPU time."""
        if self.ncpu == 1:
            t.vt = max(t.vt, self.now)
        t.vt += ns
        t.cpu_ns += ns
        self._note_inversion(t, ns)
        self.now = max(self.now, t.vt)

    # ------------------------------------------------------------ scheduling
    def ready(self) -> list[Thread]:
        out = [t for p in self.processes.values() for t in p.threads if t.runnable]
        out.sort(key=lambda t: (-t.eff_prio, t.ready_seq))
        return out

    def candidates(self) -> list[Thread]:
        """Threads that may legally execute the next step.

        The ``ncpu`` highest-priority ready threads are on a CPU.  Threads tied
        with the last of them may be there instead (round-robin timeslicing),
        unless the incumbent is SCHED_FIFO, which keeps its CPU until it blocks.
        """
        r = self.ready()
        if len(r) <= self.ncpu:
            return r
        cut = r[self.ncpu - 1].eff_prio
        sure = [t for t in r if t.eff_prio > cut]
        tied = [t for t in r if t.eff_prio == cut]
        room = self.ncpu - len(sure)
        cur = self.current
        if cur in tied and cur.policy == SCHED_FIFO and room == 1:
            tied = [cur]
        return sure + tied

    # -------------------------------------------------------------- analysis
    def blocker_of(self, t: Thread) -> tuple[Optional[Thread], bool]:
        """(thread that must act for ``t`` to continue, is that certain?)"""
        w = t.wait
        if t.state == MUTEX:
            return w.owner, True
        if t.state == REPLY:
            return w.received_by, len(w.channel.proc.live_threads()) == 1
        if t.state == JOIN:
            return w, True
        if t.state == SEND:
            live = w.channel.proc.live_threads()
            served = [x for x in live if x in w.channel.served_by] or live
            return (served[0] if served else None), len(live) == 1
        if t.state == RWLOCK:
            return (w.writer or (w.readers[0] if w.readers else None)), True
        if t.state == SEM and w.holders:
            return w.holders[0], False
        return None, False

    def _wakers(self, t: Thread) -> Optional[set[Thread]]:
        """Every thread that could possibly wake ``t``.  None = time can."""
        if t.timeout is not None or t.state in (NANOSLEEP, SIGWAIT):
            return None
        w = t.wait
        if t.state == MUTEX:
            return {w.owner} if w.owner else set()
        if t.state == JOIN:
            return {w}
        if t.state == RWLOCK:
            return set(w.readers) | ({w.writer} if w.writer else set())
        if t.state in (SEND, REPLY):
            return set(w.channel.proc.live_threads())
        if t.state == RECEIVE:
            if any(x.deadline and x.channel is w for x in self._timers):
                return None
            procs = {c.proc for c in w.connections} | {w.proc}
            if w.name:  # anyone may still look a published name up
                procs |= set(self.processes.values())
            return {x for p in procs for x in p.live_threads()} - {t}
        if t.state == WAITPID:
            return {x for p in self.processes.values() for x in p.live_threads()} - {t}
        return set(t.proc.live_threads()) - {t}  # condvar, sem, barrier

    def deadlocked(self) -> list[Thread]:
        """Greatest set of blocked threads that only each other could wake.

        Conservative: a thread is dropped from the set as soon as *anything*
        outside it might help, so a reported deadlock is permanent in the model.
        """
        blocked = [t for p in self.processes.values() for t in p.threads
                   if t.alive and not t.runnable]
        wakers = {t: self._wakers(t) for t in blocked}
        stuck = {t for t in blocked if wakers[t] is not None}
        changed = True
        while changed:
            changed = False
            for t in list(stuck):
                if any(w.alive and w not in stuck for w in wakers[t]):
                    stuck.discard(t)
                    changed = True
        # Idle servers and idle workers are not a defect by themselves.
        if not any(t.state in (SEND, REPLY, MUTEX, RWLOCK, BARRIER) for t in stuck):
            return []
        return [t for t in blocked if t in stuck]

    def cycle(self, stuck: Iterable[Thread]) -> list[Thread]:
        """The most telling wait-for cycle inside ``stuck``.

        Several threads may be able to serve a channel, so each wait can have
        more than one outgoing edge.  Shortest cycle wins; one that passes
        through a thread merely waiting in pthread_join() is a last resort.
        """
        pool = list(stuck)
        best: list[Thread] = []
        best_cost = 1 << 30
        for start in pool:
            cost = {start: 0}
            prev: dict[Thread, Thread] = {}
            todo = [start]
            while todo:
                todo.sort(key=cost.__getitem__)
                t = todo.pop(0)
                for n in self._blockers(t):
                    if n not in pool:
                        continue
                    c = cost[t] + 1 + (100 if n.state == JOIN else 0)
                    if n is start:
                        if c < best_cost:
                            path = [t]
                            while path[-1] is not start:
                                path.append(prev[path[-1]])
                            best, best_cost = path[::-1], c
                    elif c < cost.get(n, 1 << 30):
                        cost[n], prev[n] = c, t
                        if n not in todo:
                            todo.append(n)
        return best

    def _blockers(self, t: Thread) -> list[Thread]:
        """Threads that could end this wait directly (empty for idle waits)."""
        w = t.wait
        if t.state == SEND:
            live = [x for x in w.channel.proc.live_threads() if x is not t]
            return [x for x in live if x in w.channel.served_by] or live
        b, _ = self.blocker_of(t)
        return [b] if b else []

    def describe_wait(self, t: Thread) -> str:
        w = t.wait
        if t.state in (SEND, REPLY):
            return w.channel.label
        if t.state == RECEIVE:
            return w.label
        if t.state in (MUTEX, CONDVAR, SEM, BARRIER, RWLOCK):
            return w.label
        if t.state == JOIN:
            return w.label
        return ""

    def _note_inversion(self, runner: Thread, ns: int) -> None:
        """Charge CPU time to a priority inversion: a high-priority thread H
        waits for L, and ``runner`` (strictly between them) keeps L off the CPU.
        """
        for p in self.processes.values():
            for h in p.threads:
                if h.runnable or not h.alive or h.eff_prio <= runner.eff_prio:
                    continue
                low, seen = h, set()
                while low is not None and not low.runnable and low not in seen:
                    seen.add(low)
                    low, _ = self.blocker_of(low)
                if low is None or low in seen or low is runner or not low.runnable:
                    continue
                if low.eff_prio < runner.eff_prio and len(
                        [x for x in self.ready() if x.eff_prio > low.eff_prio]) >= self.ncpu:
                    key = (h.label, low.label, runner.label)
                    rec = self.inversions.setdefault(key, dict(
                        ns=0, at=self.now, h=h.eff_prio, low=low.eff_prio, m=runner.eff_prio,
                        state=h.state, on=self.describe_wait(h)))
                    rec["ns"] += ns

    def snapshot(self) -> list[dict]:
        """pidin-style picture of every live thread."""
        rows = []
        for p in self.processes.values():
            for t in p.threads:
                if not t.alive:
                    continue
                b, _ = self.blocker_of(t) if not t.runnable else (None, True)
                rows.append(dict(pid=p.pid, tid=t.tid, name=t.label, prio=t.eff_prio,
                                 base=t.base_prio, policy={1: "f", 2: "r"}.get(t.policy, "o"),
                                 state=t.state, on=self.describe_wait(t),
                                 blocked_by=b.label if b else ""))
        return rows
