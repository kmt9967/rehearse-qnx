# The kernel model: what it assumes, and where that comes from

The model was written from the public QNX 8.0 documentation. Constants such as error numbers,
channel flags and structure sizes were compared with the QNX definitions in the Rust
[`libc`](https://github.com/rust-lang/libc) crate. Links below go to the *QNX C Library
Reference* and the *System Architecture* guide.

## Documented behaviour that the model follows

| Topic | Rule | Source |
|---|---|---|
| Messages | The sender is SEND-blocked until received, then REPLY-blocked until answered. Data is copied; the smaller of the two sizes counts | [MsgSend](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsend.html), [MsgReply](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreply.html) |
| Order | Higher priority first, then oldest first. Pulses and messages share the queue. Among receivers the last one to wait is served first (LIFO) | [Channels](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Channels.html) |
| Priority inheritance | A receiving thread takes over the sender's priority, unless `_NTO_CHF_FIXED_PRIORITY` is set. Servers are boosted while a more urgent client is SEND-blocked | [Server boost](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Server_boost.html) |
| Unblocking | With `_NTO_CHF_UNBLOCK`, a timeout or signal does not release a REPLY-blocked client. The server gets `_PULSE_CODE_UNBLOCK` and has to answer | [ChannelCreate](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/channelcreate.html) |
| Small buffers | A pulse that does not fit into the receive buffer makes `MsgReceive()` fail with `EFAULT` | [MsgReceive](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgreceive.html) |
| Events | `MsgDeliverEvent()` accepts only registered events by default, otherwise `EACCES` | [MsgRegisterEvent](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgregisterevent.html) |
| Names | `name_attach()` sets `_NTO_CHF_DISCONNECT`, `_NTO_CHF_UNBLOCK` and `_NTO_CHF_COID_DISCONNECT` | [name_attach](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_attach.html) |
| Timeouts | `TimerTimeout()` arms the next blocking call only, and only for the listed states | [TimerTimeout](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/t/timertimeout.html) |
| Mutexes | Default type is error-checking: `EDEADLK` on relock, `EPERM` for a stranger. Default protocol is priority inheritance. Unlocking passes the mutex to the most urgent waiter | [pthread_mutexattr_settype](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/p/pthread_mutexattr_settype.html), [pthread_mutex_unlock](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/p/pthread_mutex_unlock.html) |
| Condition variables | A signal without a waiter is lost. A woken thread competes for the mutex again | [pthread_cond_wait](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/p/pthread_cond_wait.html) |

## Assumptions

These are our choices where the documentation is silent or where a model has to simplify.

1. **Threads switch at calls only.** The machine code between two visible calls runs as a unit.
   Data races on plain variables, and bugs that need one, are not found.
2. **Priorities pick the candidates, nothing else does.** Round-robin and sporadic scheduling are
   treated as "any thread tied for the CPU may run". Processor affinity and adaptive
   partitioning are ignored.
3. **Semaphores and mutexes are handed over directly.** A thread that posts or unlocks gives the
   object to the waiter at once. A third thread cannot snatch it in between.
4. **No spurious wakeups** from `pthread_cond_wait()`. POSIX allows them.
5. **A program is "up" when it has published a name, or when all its threads wait.** The next
   program starts then, as with `server & waitfor /dev/name/local/server`. Use `--race-start` to
   start all programs at once.
6. **Time is virtual.** A kernel call costs 1 µs, a library call 50 ns, code 0.25 ns per byte. A
   timer fires when its time has come and no sooner, unless `--jitter` lets it overtake busy
   threads. Without `--jitter` the model therefore believes that "100 ms is enough".
7. **Some event constants are inferred.** `SIGEV_PULSE`, `SIGEV_UNBLOCK` and `SIGEV_SEM` are set
   through macros, and we had no public source for their values. The bundled headers and the model
   agree with each other. A `qcc`-built program that uses different values would be reported as
   delivering an unsupported event, not silently misread.
8. **Files are private.** Programs see an empty file system, or a directory given with `--root`,
   read-only. Writes stay in memory.

## When is it a deadlock?

After each step the model looks for the largest set of blocked threads in which every thread can
only be woken by another member of the set. A thread leaves the set as soon as anything outside
might help: a timer, a running thread that could post the semaphore, another process that holds a
connection. What remains can never run again.

A server that waits in `MsgReceive()` with nobody to talk to is doing its job. Such a run ends as
"idle", not as a failure. A process in which every thread waits on something internal, for
example on a condition variable, is reported as a hang.

## Deliberate strictness

A run also fails when the program does something that QNX answers with an error the program almost
certainly did not want: replying twice, unlocking another thread's mutex, sending on a closed
connection. `rehearse explain` lists all of them.
