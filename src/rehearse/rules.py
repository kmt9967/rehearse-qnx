"""What each finding means, why QNX behaves that way, and how to fix it."""
from __future__ import annotations

import re
from dataclasses import dataclass

_B = "https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino."
ARCH, LIB = _B + "sys_arch/topic/", _B + "lib_ref/topic/"


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    meaning: str
    fix: str
    doc: str


_RULES = [
    Rule("deadlock", "Deadlock",
         "A group of threads wait for each other in a circle. On QNX a circle can mix kernel "
         "objects: SEND- and REPLY-blocked clients, mutex owners, joins. No timeout is armed, so "
         "nothing in the system will ever break it.",
         "Give your processes a sending order: clients send to servers, never the other way "
         "round. When a server has news for a client, notify it with a pulse "
         "(MsgSendPulse, MsgDeliverEvent), which does not block, and let the client ask for the "
         "data. Never hold a mutex across MsgSend().",
         ARCH + "ipc_Robust.html"),
    Rule("abandoned-client", "Client waits for a reply that never comes",
         "A client is SEND- or REPLY-blocked on a server that is alive but will never answer it. "
         "A timeout does not rescue the client if the channel has _NTO_CHF_UNBLOCK set (every "
         "name_attach() channel has): the kernel sends the server a _PULSE_CODE_UNBLOCK and "
         "leaves the client blocked until the server replies.",
         "Reply to every rcvid on every path. Handle _PULSE_CODE_UNBLOCK: the pulse value is the "
         "rcvid, so answer it with MsgError(rcvid, ETIMEDOUT) or finish the request.",
         LIB + "c/channelcreate.html"),
    Rule("hang", "Hang",
         "Every thread of a process waits for something inside that process, and nothing is left "
         "that could provide it. The usual cause is a lost wakeup: a condition variable was "
         "signalled before anyone waited on it. Condition variables do not remember signals.",
         "Keep the state in a variable protected by the mutex, and wait in a loop: "
         "while (!ready) pthread_cond_wait(&cv, &m).",
         LIB + "p/pthread_cond_wait.html"),
    Rule("priority-inversion", "Priority inversion",
         "A high-priority thread waited for a low-priority one, while a thread with a priority "
         "in between used the CPU. QNX prevents this through priority inheritance on messages "
         "and mutexes, so something switched inheritance off: _NTO_CHF_FIXED_PRIORITY, "
         "PTHREAD_PRIO_NONE, or waiting on a semaphore or condition variable, which have no "
         "owner to boost.",
         "Remove _NTO_CHF_FIXED_PRIORITY from the channel or use PTHREAD_PRIO_INHERIT (the "
         "default). Replace a semaphore used as a lock with a mutex.",
         ARCH + "ipc_Server_boost.html"),
    Rule("reply-to-pulse", "Reply to a pulse",
         "MsgReceive() returned 0, which means it received a pulse. Nobody waits for an answer "
         "to a pulse, and MsgReply() with rcvid 0 fails.",
         "Check rcvid == 0 first and handle the pulse code.", LIB + "m/msgreceive.html"),
    Rule("double-reply", "Reply to a client that is gone",
         "The rcvid was already answered, or the client left. After a successful reply the rcvid "
         "is dead; MsgReply() fails with ESRCH.",
         "Reply exactly once per rcvid. When requests are parked for later, forget the rcvid as "
         "soon as it has been answered or a disconnect or unblock pulse arrives.",
         LIB + "m/msgreply.html"),
    Rule("reply-never-sent", "Server ended without replying",
         "A process exited while clients were still REPLY-blocked on it. Their MsgSend() returns "
         "-1 with ESRCH.",
         "Drain the receive loop and reply with MsgError() before exiting.",
         LIB + "m/msgsend.html"),
    Rule("unregistered-event", "Event was never registered",
         "QNX 8.0 accepts only registered events by default. MsgDeliverEvent() with a plain "
         "sigevent from another process fails with EACCES, and the client never hears anything. "
         "Code ported from QNX 7 often depends on the old behaviour.",
         "In the client, call MsgRegisterEvent(&event, coid) before sending the event to the "
         "server. Check the result of MsgDeliverEvent().", LIB + "m/msgregisterevent.html"),
    Rule("receive-buffer-too-small", "Receive buffer cannot hold a pulse",
         "Any channel can receive pulses, and a pulse needs sizeof(struct _pulse) bytes. With a "
         "smaller buffer MsgReceive() returns -1 with EFAULT.",
         "Receive into a union of struct _pulse and your message types.",
         LIB + "n/name_attach.html"),
    Rule("send-bad-coid", "Send on a connection that is not open",
         "The connection ID does not refer to a channel, often because ConnectAttach() or "
         "name_open() failed and its -1 was never checked. MsgSend() fails with EBADF.",
         "Check the result of ConnectAttach() and name_open().", LIB + "c/connectattach.html"),
    Rule("mutex-relock", "Mutex locked twice by the same thread",
         "QNX treats default mutexes as error-checking: the second pthread_mutex_lock() returns "
         "EDEADLK and does not lock. If the result is ignored, the first unlock releases the "
         "mutex while the code still believes it is protected.",
         "Split the function into a locked and an unlocked variant, or use "
         "PTHREAD_MUTEX_RECURSIVE on purpose.", LIB + "p/pthread_mutexattr_settype.html"),
    Rule("mutex-not-owner", "Mutex unlocked by a thread that does not own it",
         "pthread_mutex_unlock() returns EPERM and the mutex stays as it was.",
         "Unlock in the thread that locked. To signal another thread use a semaphore or a "
         "condition variable.", LIB + "p/pthread_mutex_unlock.html"),
    Rule("mutex-owner-died", "Thread ended while holding a mutex",
         "Nobody can unlock a normal mutex any more; the next thread to lock it waits for ever.",
         "Unlock on every exit path, or make the mutex PTHREAD_MUTEX_ROBUST and handle "
         "EOWNERDEAD.", LIB + "p/pthread_mutex_lock.html"),
    Rule("condwait-without-mutex", "Condition wait without the mutex",
         "pthread_cond_wait() was called by a thread that does not own the mutex.",
         "Lock the mutex first; the wait releases and re-acquires it.",
         LIB + "p/pthread_cond_wait.html"),
    Rule("reply-truncated", "Reply larger than the client's buffer",
         "The kernel copies only as much as the client offered. The rest is lost silently.",
         "Agree on sizes in the message header, or send the size first.",
         LIB + "m/msgreply.html"),
    Rule("crash", "Crash", "The program made an invalid memory access. On a target it would get "
         "SIGSEGV.", "Look at the schedule: if it only happens in some runs, an object is used "
         "before another thread initialised it or after it was freed.", ARCH + "ipc.html"),
    Rule("assertion", "Assertion failed", "assert() was false under this schedule.",
         "The assumption in the assertion does not hold for every order of events.",
         ARCH + "ipc.html"),
    Rule("abort", "Program aborted", "The program called abort().",
         "Follow the schedule to the call.", ARCH + "ipc.html"),
    Rule("stack-smash", "Stack buffer overflow", "The stack protector found an overwritten "
         "guard value.", "Check the bounds of local buffers in that function.",
         ARCH + "ipc.html"),
    Rule("bad-free", "Invalid free", "free() got a pointer that is not a live heap block.",
         "Look for a second free() on another path.", ARCH + "ipc.html"),
]
RULES = {r.id: r for r in _RULES}


def _names(labels: list[str]) -> str:
    """Drop the process prefix when every thread is in the same process."""
    procs = {x.split("/")[0] for x in labels}
    short = [x.split("/")[-1] if len(procs) == 1 else
             x.split("/")[0] if x.endswith("/main") else x for x in labels]
    return short[0] if len(short) == 1 else ", ".join(short[:-1]) + " and " + short[-1]


def classify(out) -> Rule:
    """The rule that best describes a failed outcome."""
    if out.kind == "deadlock":
        return RULES["deadlock" if out.cycle else "abandoned-client"]
    if out.errors:
        return RULES.get(out.errors[0]["rule"], RULES["crash"])
    return RULES["hang"]


def headline(out) -> str:
    """One plain sentence about what went wrong."""
    if out.kind == "deadlock" and out.cycle:
        tail = "wait for each other" if len(out.cycle) == 2 else "wait for each other in a circle"
        return f"{_names(out.cycle)} {tail}"
    if out.kind == "deadlock":
        s = next(s for s in out.stuck if s["state"] in ("SEND", "REPLY", "MUTEX", "RWLOCK",
                                                       "BARRIER"))
        what = {"REPLY": "a reply that never comes", "SEND": "a server that never receives"}
        return f"{_names([s['name']])} waits for {what.get(s['state'], s['on'])}"
    if out.errors:
        e = out.errors[0]
        if e["rule"] == "priority-inversion":  # the full sentence has every number in it
            who = re.findall(r"(\S+) \(priority \d+\)", e["text"])
            if len(who) == 3:
                a, b, c = (_names([w]) for w in who)
                return f"{a} waited for {b} while {c} had the CPU"
        return e["text"]
    s = next((s for s in out.stuck if s["state"] != "JOIN"), out.stuck[0])
    return f"{_names([s['name']])} waits on {s['on'] or s['state']} and nothing can wake it"
