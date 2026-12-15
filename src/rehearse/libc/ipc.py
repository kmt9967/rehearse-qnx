"""QNX native IPC: channels, connections, messages, pulses, events, names.

Struct layouts follow the QNX 8.0 C Library Reference ("_pulse", "sigevent",
"_msg_info").  Every kernel call that other threads can observe is a scheduling
point (``visible=True``).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any

from .. import kernel as K
from ..machine import CallInfo, api

PULSE_SIZE = 24
IOV = struct.Struct("<QQ")
MI_UNBLOCK_REQ = 0x100
SIGEV_NONE, SIGEV_SIGNAL, SIGEV_PULSE, SIGEV_UNBLOCK, SIGEV_SEM = 0, 1, 4, 5, 9
SIGEV_HANDLE = 0x7E570000  # private encoding of a registered event


@dataclass
class Buf:
    """The client's half of a message transfer, for MsgRead and MsgWrite."""

    data: bytes
    guest: Any
    reply: list[tuple[int, int]]


def iovs(g, ptr: int, n: int) -> list[tuple[int, int]]:
    return [IOV.unpack(g.read(ptr + 16 * i, 16)) for i in range(n)]


def gather(g, parts) -> bytes:
    return b"".join(g.read(a, n) for a, n in parts)


def scatter(g, parts, data: bytes, offset: int = 0) -> int:
    """Copy ``data`` into a list of buffers, starting ``offset`` bytes in."""
    pos = done = 0
    for a, n in parts:
        if data and pos + n > offset:
            skip = offset - pos
            chunk = data[:n - skip]
            g.write(a + skip, chunk)
            data = data[len(chunk):]
            done += len(chunk)
            offset += len(chunk)
        pos += n
    return done


def s64(v: int) -> int:
    v &= (1 << 64) - 1
    return v - ((v >> 63) << 64)


def s32(v: int) -> int:
    v &= (1 << 32) - 1
    return v - ((v >> 31) << 32)


def _buf(a: int, n: int) -> list[tuple[int, int]]:
    return [(a, n)] if n else []


# --------------------------------------------------------------- channels
@api("ChannelCreate ChannelCreate_r", "u", visible=True, style="errno")
def channel_create(c: CallInfo, flags):
    return c.k.channel_create(c.t, flags)


@api("ChannelDestroy ChannelDestroy_r", "i", visible=True, style="errno")
def channel_destroy(c, chid):
    return c.k.channel_destroy(c.t, chid)


@api("ConnectAttach ConnectAttach_r", "uiiui", visible=True, style="errno")
def connect_attach(c, nd, pid, chid, index, flags):
    return c.k.connect_attach(c.t, pid, chid, index, flags)


@api("ConnectDetach ConnectDetach_r name_close", "i", visible=True, style="errno")
def connect_detach(c, coid):
    # A server passes the scoid from a disconnect pulse here; that only frees
    # kernel bookkeeping which the model does not need.
    if coid not in c.t.proc.connections and coid & K.SIDE_CHANNEL:
        return 0
    return c.k.connect_detach(c.t, coid)


@api("ConnectFlags ConnectFlags_r", "iiuu", style="errno")
def connect_flags(c, pid, coid, mask, bits):
    cn = c.t.proc.connections.get(coid)
    if cn is None:
        return K.Err(K.EINVAL)
    old, cn.flags = cn.flags, (cn.flags & ~mask) | (bits & mask)
    return old


@api("ConnectServerInfo ConnectServerInfo_r", "iip", style="errno")
def connect_server_info(c, pid, coid, info):
    for cid in sorted(c.t.proc.connections):
        cn = c.t.proc.connections[cid]
        if cid >= coid and cn.channel:
            if info:
                _fill_info(c.g, info, cn.channel.proc.pid, 0, cn.chid, cn.scoid, cid, 0, 0, 0, 0)
            return cid
    return K.Err(K.EINVAL)


# ------------------------------------------------------------------- send
def _send(c: CallInfo, coid: int, data: bytes, rparts):
    g = c.g
    cap = sum(n for _, n in rparts)
    r = yield c.k.msg_send(c.t, coid, Buf(data, g, rparts), len(data), cap)
    if isinstance(r, K.Err):
        return r
    status, payload, n = r
    if payload:
        scatter(g, rparts, payload[:n])
    return status


@api("MsgSend MsgSend_r MsgSendnc MsgSendnc_r", "ipppp", "l", True, "errno")
def msg_send(c, coid, smsg, sbytes, rmsg, rbytes):
    return _send(c, coid, c.g.read(smsg, sbytes), _buf(rmsg, rbytes))


@api("MsgSendv MsgSendv_r MsgSendvnc MsgSendvnc_r", "ipppp", "l", True, "errno")
def msg_sendv(c, coid, siov, sparts, riov, rparts):
    return _send(c, coid, gather(c.g, iovs(c.g, siov, sparts)), iovs(c.g, riov, rparts))


@api("MsgSendsv MsgSendsv_r MsgSendsvnc MsgSendsvnc_r", "ipppp", "l", True, "errno")
def msg_sendsv(c, coid, smsg, sbytes, riov, rparts):
    return _send(c, coid, c.g.read(smsg, sbytes), iovs(c.g, riov, rparts))


@api("MsgSendvs MsgSendvs_r MsgSendvsnc MsgSendvsnc_r", "ipppp", "l", True, "errno")
def msg_sendvs(c, coid, siov, sparts, rmsg, rbytes):
    return _send(c, coid, gather(c.g, iovs(c.g, siov, sparts)), _buf(rmsg, rbytes))


@api("MsgSendPulse MsgSendPulse_r", "iiil", "i", True, "errno")
def msg_send_pulse(c, coid, prio, code, value):
    if not -128 <= code <= 127:
        return K.Err(K.EINVAL)
    return c.k.pulse_send(c.t, coid, prio, code, value)


# ---------------------------------------------------------------- receive
def _fill_info(g, p, pid, tid, chid, scoid, coid, prio, flags, msglen, srclen, dstlen=0):
    g.write(p, struct.pack("<IIiiiiihhqqqII", 0, 0, pid, tid, chid, s32(scoid), coid, prio,
                           flags, msglen, srclen, dstlen, 0, 0))


def _info_for(c, info: int, m: K.Message, got: int) -> None:
    _fill_info(c.g, info, m.client.proc.pid, m.client.tid, m.channel.chid, m.scoid, m.coid,
               m.client.eff_prio, MI_UNBLOCK_REQ if m.unblock_sent else 0, got, m.nbytes,
               m.reply_cap)


def _receive(c: CallInfo, chid, parts, info, pulses_only=False):
    g, cap = c.g, sum(n for _, n in parts)
    r = yield c.k.msg_receive(c.t, chid, pulses_only)
    if isinstance(r, K.Err):
        return r
    if isinstance(r, K.Pulse):
        if cap < PULSE_SIZE:
            # Doc (name_attach): "If the receive buffer ... isn't large enough to
            # hold a pulse, then MsgReceive() returns -1 with errno set to EFAULT"
            c.k.finding("receive-buffer-too-small", "error", c.t,
                        f"a pulse arrived but the receive buffer is only {cap} bytes; "
                        f"MsgReceive fails with EFAULT (struct _pulse needs {PULSE_SIZE})",
                        site=hex(c.frame.ret), where=g.where(c.frame.ret))
            return K.Err(K.EFAULT)
        scatter(g, parts, struct.pack("<HHb3xqi4x", 0, 0, r.code, s64(r.value), s32(r.scoid)))
        return 0
    data = r.payload.data[:cap]
    scatter(g, parts, data)
    if info:
        _info_for(c, info, r, len(data))
    return r.rcvid


@api("MsgReceive MsgReceive_r", "ippp", "i", True, "errno")
def msg_receive(c, chid, msg, n, info):
    return _receive(c, chid, _buf(msg, n), info)


@api("MsgReceivev MsgReceivev_r", "ippp", "i", True, "errno")
def msg_receivev(c, chid, iov, parts, info):
    return _receive(c, chid, iovs(c.g, iov, parts), info)


@api("MsgReceivePulse MsgReceivePulse_r", "ippp", "i", True, "errno")
def msg_receive_pulse(c, chid, msg, n, info):
    return _receive(c, chid, _buf(msg, n), info, True)


@api("MsgInfo MsgInfo_r", "ip", style="errno")
def msg_info(c, rcvid, info):
    m = c.k.find_rcvid(c.t, rcvid)
    if m is None:
        return K.Err(K.ESRCH)
    _info_for(c, info, m, m.nbytes)
    return 0


# ------------------------------------------------------------------ reply
@api("MsgReply MsgReply_r", "ilpp", "i", True, "errno")
def msg_reply(c, rcvid, status, msg, n):
    return c.k.msg_reply(c.t, rcvid, status, c.g.read(msg, n), n)


@api("MsgReplyv MsgReplyv_r", "ilpp", "i", True, "errno")
def msg_replyv(c, rcvid, status, iov, parts):
    data = gather(c.g, iovs(c.g, iov, parts))
    return c.k.msg_reply(c.t, rcvid, status, data, len(data))


@api("MsgError MsgError_r", "ii", "i", True, "errno")
def msg_error(c, rcvid, err):
    return c.k.msg_reply(c.t, rcvid, 0, None, 0, error=err)


def _read(c, rcvid, parts, offset):
    m = c.k.find_rcvid(c.t, rcvid)
    if m is None:
        return K.Err(K.ESRCH)
    return scatter(c.g, parts, m.payload.data[offset:offset + sum(n for _, n in parts)])


@api("MsgRead MsgRead_r", "ippp", "l", style="errno")
def msg_read(c, rcvid, msg, n, offset):
    return _read(c, rcvid, _buf(msg, n), offset)


@api("MsgReadv MsgReadv_r", "ippp", "l", style="errno")
def msg_readv(c, rcvid, iov, parts, offset):
    return _read(c, rcvid, iovs(c.g, iov, parts), offset)


def _write(c, rcvid, data, offset):
    m = c.k.find_rcvid(c.t, rcvid)
    if m is None:
        return K.Err(K.ESRCH)
    return scatter(m.payload.guest, m.payload.reply, data, offset)


@api("MsgWrite MsgWrite_r", "ippp", "l", style="errno")
def msg_write(c, rcvid, msg, n, offset):
    return _write(c, rcvid, c.g.read(msg, n), offset)


@api("MsgWritev MsgWritev_r", "ippp", "l", style="errno")
def msg_writev(c, rcvid, iov, parts, offset):
    return _write(c, rcvid, gather(c.g, iovs(c.g, iov, parts)), offset)


# ----------------------------------------------------------------- events
@dataclass
class SigEvent:
    notify: int
    un1: int
    value: int
    code: int
    prio: int

    @property
    def kind(self) -> int:
        return self.notify & 0xF


def read_event(g, p: int) -> SigEvent:
    return SigEvent(*struct.unpack("<i4xQqhh", g.read(p, 28)))


def fire_event(m, proc: K.Process, e: SigEvent, label: str) -> int:
    """Deliver an event inside ``proc``; returns an errno value."""
    k = m.kernel
    if e.kind == SIGEV_PULSE:
        cn = proc.connections.get(s32(e.un1))
        if cn is None or cn.channel is None:
            return K.EBADF
        prio = e.prio if e.prio > 0 else proc.threads[0].base_prio
        k.log(None, "pulse-send", f"{label}: pulse code {e.code} to {cn.channel.label}",
              channel=cn.channel.label, server=cn.channel.proc.name, code=e.code)
        k._queue_pulse(cn.channel, K.Pulse(e.code, e.value, prio, cn.scoid, origin=label))
        return 0
    if e.kind == SIGEV_SEM:
        from .pthread import semaphore
        k.sem_post(proc.threads[0], semaphore(proc.ctx, e.un1))
        return 0
    if e.kind == SIGEV_NONE:
        return 0
    m.unsupported = (f"{proc.name} uses event type {e.kind}; "
                     "only pulses and semaphores are modelled")
    return K.ENOTSUP


def event_channel(proc: K.Process, e: SigEvent):
    if e.kind != SIGEV_PULSE:
        return None
    cn = proc.connections.get(s32(e.un1))
    return cn.channel if cn else None


@api("MsgRegisterEvent MsgRegisterEvent_r", "pi", "i", True, "errno")
def msg_register_event(c, ev, coid):
    cn = c.t.proc.connections.get(coid)
    if cn is None and coid != K.SIDE_CHANNEL:  # SYSMGR_COID always exists
        return K.Err(K.EINVAL)
    e = read_event(c.g, ev)
    if e.notify == SIGEV_HANDLE:
        return K.Err(K.EINVAL)
    table = c.g.libc.setdefault("events", {})
    h = len(table) + 1
    table[h] = (e, cn.channel.proc if cn and cn.channel else None)
    c.g.write(ev, struct.pack("<i4xQqhh", SIGEV_HANDLE, h, e.value, e.code, e.prio))
    return 0


@api("MsgUnregisterEvent MsgUnregisterEvent_r", "p", "i", True, "errno")
def msg_unregister_event(c, ev):
    e = read_event(c.g, ev)
    table = c.g.libc.get("events", {})
    if e.notify != SIGEV_HANDLE or table.get(e.un1) is None:
        return K.Err(K.EINVAL)
    table[e.un1] = None
    return 0


@api("MsgDeliverEvent MsgDeliverEvent_r", "ip", "i", True, "errno")
def msg_deliver_event(c, rcvid, ev):
    e = read_event(c.g, ev)
    target = c.t.proc if rcvid == 0 else c.k.clients.get(rcvid)
    if target is None or target.exited:
        return K.Err(K.ESRCH)
    if e.notify == SIGEV_HANDLE:
        entry = target.ctx.libc.get("events", {}).get(e.un1)
        if entry is None:
            return K.Err(K.EINVAL)
        e, server = entry
        if server is not None and server is not c.t.proc:
            return K.Err(K.EACCES)
    elif target is not c.t.proc:
        # Doc (sigevent): "By default, you can use only registered events"
        c.k.finding("unregistered-event", "error", c.t,
                    f"MsgDeliverEvent to {target.name} with an event it never passed to "
                    f"MsgRegisterEvent(); QNX 8.0 rejects it with EACCES by default",
                    site=hex(c.frame.ret), where=c.g.where(c.frame.ret))
        return K.Err(K.EACCES)
    r = fire_event(c.m, target, e, f"event from {c.t.label}")
    return K.Err(r) if r else 0


# ----------------------------------------------------------- name service
@api("name_attach", "ppu", "p", True, "null")
def name_attach(c, dpp, path, flags):
    r = c.k.name_attach(c.t, c.g.cstr(path).decode(errors="replace") if path else "")
    if isinstance(r, K.Err):
        return r
    a = c.g.malloc(32)
    c.g.write(a, struct.pack("<Qiiii", dpp, r, r, 0, 0) + bytes(8))
    return a


@api("name_detach", "pu", "i", True, "errno")
def name_detach(c, att, flags):
    chid = c.g.i32(att + 8)
    c.g.mfree(att)
    return c.k.channel_destroy(c.t, chid)


@api("name_open", "pi", "i", True, "errno")
def name_open(c, path, flags):
    # Doc (name_attach example): a local server may reject every system message,
    # so a successful name_open() does not depend on the server answering one.
    name = c.g.cstr(path).decode(errors="replace")
    r = c.k.name_open(c.t, name)
    if isinstance(r, K.Err) and r == K.ENOENT:
        c.k.log(c.t, "name-missing", f"name_open(\"{name}\") found no server", name=name)
    return r
