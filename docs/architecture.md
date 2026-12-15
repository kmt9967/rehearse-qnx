# Architecture

Rehearse is a Python program of about 6,600 lines. It has two dependencies: the
[Unicorn](https://www.unicorn-engine.org/) CPU emulator and
[pyelftools](https://github.com/eliben/pyelftools).

| File | Job |
|---|---|
| `elf.py` | Reads a QNX ELF file: segments, relocations, imports, symbols, source lines, inlined calls |
| `abi.py` | Register and stack conventions of x86_64 and AArch64, `va_list`, `long double` |
| `machine.py` | One emulated CPU and address space per process; threads as saved register sets; the bridge from a guest call to a handler |
| `libc/` | Handlers for the QNX C library: `ipc.py`, `timers.py`, `pthread.py`, `std.py`, `stdio.py` |
| `kernel.py` | The kernel model. Pure state and rules, no emulator, no I/O, no real time |
| `explore.py` | Runs a scenario under a schedule, searches, shrinks, replays |
| `rules.py` | What each finding means, how to fix it, which QNX page covers it |
| `report.py`, `report.html` | The visual report: a single file that works offline |
| `build.py`, `sdk/` | `rehearse cc`: calls `qcc`, or a bundled clang with clean-room headers |
| `cli.py` | The command |

## The life of one `MsgSend()`

1. The guest executes `call MsgSend`. The loader pointed that import at a *trap* address, one
   slot per function, so the CPU stops there.
2. `MsgSend` is a *visible* call: other threads can notice when it happens. The thread is parked
   in front of it, with nothing done yet, and the scheduler is asked who goes next.
3. When this thread is chosen, the handler in `libc/ipc.py` reads the arguments from `rdi`,
   `rsi`, ... or `x0`, `x1`, ... and the message bytes from guest memory, and calls
   `Kernel.msg_send()`.
4. The model finds the connection and its channel. If a thread is RECEIVE-blocked there, the
   message is delivered, the server inherits the client's priority, and the client becomes
   REPLY-blocked. If not, the client becomes SEND-blocked.
5. The handler is a Python generator. It is suspended, together with the thread, until
   `MsgReply()` wakes it. Then it copies the reply into guest memory, sets `errno` or the return
   register, and the guest continues.
6. After each step the kernel looks for a set of blocked threads that only wait for each other.

## Schedules

A run is a list of decisions, each a choice among the threads that may run. Option 0 always means
"carry on with the thread that is already running". A schedule is stored as the decisions that
differ from 0:

```json
{ "0": 1 }
```

reads "at the first decision take the second option, otherwise carry on". This gives three things
for free. The empty schedule is the most ordinary run there is. The size of a schedule says how
unusual a run was. And shrinking is delta debugging on a small dictionary.

Only *visible* calls are decision points. Everything in between, such as computing, `printf` into
a buffer or `malloc`, cannot be noticed by another thread without a data race, so running it at
once loses no outcome. That keeps the number of schedules small enough for a complete search of
small programs.

Which threads are offered depends on the priorities: with *n* CPUs, the *n* highest-priority ready
threads run, and threads that tie with the last of them may run instead.

## Speed

A run of a small program takes about 2 to 5 ms. Creating a CPU and translating the program's code
would take ten times as long, so CPUs are pooled: after a run, the memory that the program wrote is
restored and the translated code stays. `test_memory_is_clean_between_runs` checks that nothing
leaks from one run to the next.

## Decisions, and what they cost

| Decision | Instead of | Why | Cost |
|---|---|---|---|
| Emulate the binary | Recompile against a mock library | Tests what ships; works for both targets and without source | Every libc call must be modelled |
| Model the kernel | Boot QNX in a virtual machine | Full control of the scheduler; a state that can be inspected; milliseconds per run; no licence on CI | The model can be wrong, hence `docs/testing.md` |
| Threads switch at calls only | At every instruction | Far fewer schedules, exact replay | No data races |
| Report only certain deadlocks | Guess from timeouts | No false alarms: a set is reported only if nothing outside it could help | Some stuck states are called "idle" |
| Stop at unknown calls | Return 0 and carry on | A pass must mean something | Some programs cannot be rehearsed yet |
