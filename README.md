# Rehearse

**Run your compiled QNX 8.0 program through the thread schedules your target might pick, on your own computer, and replay the one that deadlocks.**

[Video, 2:46](https://www.youtube.com/watch?v=DrVWnpAlnPY) ·
[Live report](https://kmt9967.github.io/rehearse-qnx/reports/two-processes.html) ·
[Codelab](https://kmt9967.github.io/rehearse-qnx/codelab.html) ·
[How the model works](docs/kernel-model.md) ·
[Evidence](docs/testing.md)

QNX programs talk by sending messages, and a sender stays blocked until it gets a reply. If a
map service asks navigation for a position while navigation is asking the map for tiles, both
wait for ever. Whether that happens depends on who gets the CPU first. Your test bench picks
one order, nearly always the same one. The car picks another.

The [QNX System Architecture guide](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Robust.html)
says that simulation tools are often used to make sure such a system cannot deadlock. Those
tools check a *model* you write by hand. Rehearse checks the *binary* you are going to ship:

```console
$ rehearse run map navigation display          # the ordinary order: all is well
navigation: 168 tiles loaded
map: redraw around tile 42
display: redraw requested

$ rehearse explore map navigation display      # the other orders

DEADLOCK  map and navigation wait for each other

  > map/main                   SEND-blocked on navigation:ch1 (navigation), needs navigation/main
      in MsgSend()  vehicle.h:21, called from map.c:25
  > navigation/main            SEND-blocked on map:ch1 (map), needs map/main
      in MsgSend()  vehicle.h:21, called from navigation.c:12

  Schedule: 1 deviation from the ordinary one, on 1 CPU:
    step 6: display/main gets to name_open() display.c:6 before navigation/main goes on
```

![The report: who waits for whom, and the schedule step by step](assets/report.png)

## Try it in two minutes

You need Python 3.10 or later. You do not need a QNX licence, a target, or a virtual machine for
this. Rehearse was developed and tested on Windows 11. It is plain Python, and its dependencies
have packages for Linux and macOS, but we have not tested it there.

```console
pip install "rehearse-qnx[cc] @ git+https://github.com/kmt9967/rehearse-qnx"
rehearse demo
```

`rehearse demo` compiles a 90-line QNX program, finds its deadlock, and writes
`rehearse-demo/report.html`.

## Use it on your own program

| | |
|---|---|
| **QNX version** | QNX SDP 8.0 |
| **Target architecture** | x86_64 and AArch64, dynamically linked ELF, as `qcc` produces them |
| **Toolchain** | `qcc` from QNX SDP 8.0 (`-Vgcc_ntox86_64` or `-Vgcc_ntoaarch64le`) |
| **Runs on** | your development computer (tested on Windows 11); nothing is installed on the target |

With the SDP installed, build as usual, keep the symbols (`-g`), and explore:

```console
qcc -Vgcc_ntoaarch64le -g -o navigation navigation.c
rehearse check navigation                       # is everything it calls modelled?
rehearse explore "map -v" navigation display    # several programs, started in order
```

Without the SDP, `rehearse cc file.c -o prog` compiles C against clean-room headers with a
bundled compiler (`ziglang` from PyPI) and produces an ELF with the QNX calling convention and
interpreter. That is meant for trying things out and for CI machines without a licence. When
the SDP environment is set up it calls `qcc` instead; without a licence we could not test that path.

| Command | What it does |
|---|---|
| `rehearse explore PROG...` | search for a failing schedule; `--report`, `--save`, `--json`, `--jitter`, `--exhaustive`, `--keep-going` |
| `rehearse replay FILE.json` | repeat a recorded schedule exactly, `--trace` prints every kernel call |
| `rehearse run PROG...` | run once with the ordinary schedule |
| `rehearse check FILE...` | list functions the model does not know yet |
| `rehearse explain RULE` | what a finding means, how to fix it, and the QNX page about it |
| `rehearse cc`, `rehearse demo` | compile for rehearsal, see it work |

Exit status: 0 nothing found, 1 failure found, 2 usage error or unsupported call, 3 inconclusive.
On GitHub Actions it also prints annotations that mark the blocked lines. A complete workflow is in
[examples/ci](examples/ci/rehearse-tests.yml).

## What it finds

| Example | Bug | Does one ordinary run show it? |
|---|---|---|
| [01](examples/01_callback_deadlock) | Two threads send to each other | no |
| [02](examples/02_two_processes) | Two *processes* send to each other | no |
| [03](examples/03_priority_inversion) | Priority inversion through `_NTO_CHF_FIXED_PRIORITY` | it finishes, only late |
| [04](examples/04_lost_wakeup) | `pthread_cond_wait()` that misses its signal | no |
| [05](examples/05_unblock_pulse) | Server ignores `_PULSE_CODE_UNBLOCK`, so the client's timeout does not help | yes |
| [06](examples/06_unregistered_event) | QNX 7 habit: `MsgDeliverEvent()` without `MsgRegisterEvent()` | the client just never hears anything |
| [07](examples/07_lock_over_send) | Mutex held across `MsgSend()` | yes |

Every example contains its fix behind `-DFIXED`. There are 20 kinds of finding in all:
`rehearse explain`.

## How it works

```mermaid
flowchart LR
  A["QNX ELF files<br/>x86_64 / AArch64"] --> B["Loader<br/>elf.py"]
  B --> C["Guest CPU<br/>Unicorn, one per process"]
  C -- "QNX libc or kernel call" --> D["libc/*<br/>425 functions, 115 of them<br/>scheduling points"]
  D --> E["Kernel model<br/>kernel.py"]
  E -- "who could run now?" --> F["Explorer<br/>explore.py"]
  F -- "this one" --> C
  F --> G["Shrink, replay,<br/>explain, report"]
```

1. The program's own machine code runs on an emulated CPU. Nothing is recompiled or
   instrumented.
2. Calls that leave the program (`MsgSend`, `pthread_mutex_lock`, `name_attach`, ...) go to a
   model of the QNX 8.0 kernel: channels, connections, pulses, side channels, priority
   inheritance through messages and mutexes, `TimerTimeout`, unblock pulses, registered events.
3. The model has no clock and no hidden state, so the only open question is which thread runs
   next. The explorer answers it differently each time: first the ordinary order, then every
   order with up to 0, 1 and 2 preemptions (as in [CHESS](https://www.microsoft.com/en-us/research/project/chess-find-and-reproduce-heisenbugs-in-concurrent-programs/)),
   then, if the budget allows, all of them, then randomised priorities
   ([PCT](https://www.microsoft.com/en-us/research/publication/a-randomized-scheduler-with-probabilistic-guarantees-of-finding-bugs/)).
4. A failing schedule is shrunk until every remaining deviation is necessary, and saved as a
   small JSON file that replays it exactly.

More in [docs/architecture.md](docs/architecture.md).

## Is the model right?

That is the question to ask. We have had no QNX 8.0 target to compare with, so **nothing here
is presented as behaviour observed on QNX**. What was done instead, in
[docs/testing.md](docs/testing.md):

- **Genuine QNX binaries run.** `zstd`, `lua` and `bc`, built by QNX and downloaded from its
  [package repository](https://repo.oss.qnx.com), run unmodified for both architectures. `zstd`
  with its worker threads gives the same, correct output under every schedule tried.
- **A second model disagrees nowhere.** An independent state-space search, which shares no code
  with Rehearse, predicted the set of possible end states of random concurrent programs.
- **Documented behaviour is executable.** [`conformance.c`](conformance/conformance.c) checks 65
  statements from the QNX documentation. It uses only QNX APIs, so you can also build it with
  `qcc` and run it on a target. If it fails there, that is a bug in Rehearse: please report it.
- **We measured the tests, too.** Of 100 mistakes planted in the model on purpose, the tests caught
  60. `docs/testing.md` names the parts that this leaves weak.

## Limits

- Threads can only switch at kernel and libc calls. **Data races on plain memory are not found.**
- C++ programs need `libc++.so` next to them, and C++ exceptions are untested. Thread-local
  variables (`__thread`), `fork`, sockets, `mmap` of devices, interrupts and adaptive
  partitioning are not modelled. Resource managers built on `dispatch_*` are not supported yet.
- A call the model does not know stops the run and is reported by name. It never counts as a pass.
- Virtual time only orders events. It is **not** a timing measurement of any target.
- "Every schedule was tried" refers to the model, with the inputs you gave it.

The full list of assumptions is in [docs/kernel-model.md](docs/kernel-model.md).

## Build and test from source

```console
git clone https://github.com/kmt9967/rehearse-qnx && cd rehearse-qnx
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python scripts/fetch_qnx_packages.py                # optional: genuine QNX binaries, about 2 MB
pytest -n auto
```

## Related work

[CHESS](https://www.microsoft.com/en-us/research/project/chess-find-and-reproduce-heisenbugs-in-concurrent-programs/),
[PCT](https://www.microsoft.com/en-us/research/publication/a-randomized-scheduler-with-probabilistic-guarantees-of-finding-bugs/)
and [loom](https://github.com/tokio-rs/loom) explore schedules for Windows, general and Rust
programs. [Qiling](https://github.com/qilingframework/qiling) emulates binaries of many systems,
including some QNX ones, with a single fixed schedule and a security focus. QNX's own System
Profiler shows what one run on a target did. We know of no other tool that explores the schedules
of compiled QNX programs.

## How this was made

Rehearse was written for the QNX Global Hackathon 2026. Talal Khawaja set the goal, the
constraints and the standards. The design, code, tests and documentation were produced by
Claude (Anthropic's AI model), working autonomously in Claude Code. Every result quoted here comes from a
command that was actually run, and the scripts are in this repository.

The kernel model was written from the public QNX 8.0 documentation. No QNX SDP files are
included. QNX is a trademark of BlackBerry Limited; this project is not affiliated with or
endorsed by QNX or BlackBerry.

Apache-2.0, see [LICENSE](LICENSE).
