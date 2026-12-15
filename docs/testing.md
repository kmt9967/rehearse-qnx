# Evidence: what was tested, how, and what it does not show

All numbers were measured on 15 December 2026 on one Windows 11 computer with Python 3.12.

**What is missing:** no comparison with a QNX 8.0 target or virtual machine. We had no QNX SDP
licence at the time. Linux and macOS as host systems are untested as well. A workflow that runs the
tests on all three is in [`examples/ci`](../examples/ci/rehearse-tests.yml). Everything below tests Rehearse against the documentation, against genuine
QNX binaries, and against a second implementation.

## 1. Genuine QNX binaries

`scripts/fetch_qnx_packages.py` downloads open-source packages that QNX built for QNX 8.0 from
`repo.oss.qnx.com` and checks their hashes. They are not part of this repository.

| Program | Threads | Runs | Result |
|---|---|---|---|
| `zstd -T2`, x86_64 | 5 | 150 random schedules | same output every time; a separate zstd library decompressed it to the original |
| `zstd -T2`, AArch64 | 5 | 150 random schedules | the same |
| `lua` 5.4, both | 1 | scripts using strings, tables, closures, maths | expected output |
| `bc`, both | 1 | long arithmetic | expected output |

This shows that the loader, the register conventions, the C library layer and the thread model are
good enough for programs written without Rehearse in mind. It caught several real mistakes, for
example in variadic arguments on AArch64. `xz` does not run: it needs `fcntl()`, which is not
modelled, and Rehearse says so.

Tests: [`test_genuine.py`](../tests/test_genuine.py).

## 2. A second, independent model

[`oracle.py`](../tests/oracle.py) is a small model of the same rules, written as a search over
explicit states. It shares no code with `src/`. [`differential.py`](../tests/differential.py)
generates random programs of two or three threads that use mutexes, semaphores, condition variables
and messages, lets the oracle compute every possible end state, and compares with what the emulated
binary does under Rehearse.

| | |
|---|---|
| Random programs | 400 (seeds 1 to 4) |
| Schedules executed | 118,400 |
| Programs that can get stuck | 342 |
| Programs explored completely, so that the two *sets* of end states must be equal | 389 |
| End states seen by Rehearse that the oracle calls impossible | 0 |
| End states predicted by the oracle that a complete search missed | 0 |

This would reveal a mistake in the scheduler, the explorer, the emulation or the blocking rules. It
would not reveal a misunderstanding of QNX that both models share.

Repeat: `python tests/differential.py --programs 100 --seed 1`.

## 3. Statements from the documentation

[`conformance.c`](../conformance/conformance.c) checks 65 documented statements, such as "a pulse
that does not fit into the buffer makes `MsgReceive()` fail with `EFAULT`". All 65 hold on x86_64 and
AArch64, with 1, 2 and 4 CPUs. The program uses QNX APIs only, so it can be built with `qcc` and run
on a target. That is the most valuable test that is still to be done.

## 4. The examples

Each of the seven example bugs is found with a budget of 300 schedules, and none of the seven
repaired versions produces a finding. Each failing schedule is replayed and gives the same result.
[`test_examples.py`](../tests/test_examples.py)

## 5. Robustness

- Files that are not ELF, truncated files and 150 randomly damaged copies of a program are refused
  with a message or run into a reported failure. None crashes Rehearse.
  [`test_loader.py`](../tests/test_loader.py)
- Null pointers, stack overflow, endless loops and unknown functions in the tested program are
  reported with a source line.
- The codelab is executed: every command on the page runs, and its output is compared with the page.
  [`test_codelab.py`](../tests/test_codelab.py)

## 6. Would the tests notice?

[`scripts/mutation_test.py`](../scripts/mutation_test.py) plants one deliberate mistake at a time in
the kernel model, the library layer or the explorer (a comparison turned round, a statement left
out) and runs the tests.

**60 of 100 mistakes were caught**: 54 by a failing test, 6 because the run no longer ended. The
campaign ran on a frozen copy of the sources (`--count 100 --seed 2`).

We read the 40 survivors. Some change nothing that can be observed, such as `<` instead of `<=` in a
run limit. Others are real gaps. Two of them, what `ConnectDetach()` does to other threads and
when `_PULSE_CODE_DISCONNECT` is sent, got their own tests afterwards. The model turned out to be
right in both. Still open: the tests do not notice when some less common calls, such as
`MsgSendsv()` or `pthread_barrier_destroy()`, stop being scheduling points. These parts deserve less
trust than the rest. The score was not measured again.

An earlier campaign is not counted. It ran while the sources were being edited, so its result meant
nothing.

The differential campaign of section 2 is not part of this measurement.

## 7. Speed

See [benchmark.md](benchmark.md). One result there speaks against us: on our small examples a random
order finds the bug after about 2 runs, the systematic search after 4 to 28.
