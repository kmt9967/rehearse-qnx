# Benchmark

Written by `scripts/benchmark.py`. Rehearse 1.0.0, Python 3.12.2, Windows 11, AMD64, one core. Times are wall-clock times on the host computer; they are not measurements of a QNX target.

## Finding the bug

| Example | Target | Finding | Found in run | Deviations | Time |
|---|---|---|---:|---:|---:|
| 01_callback_deadlock | x86_64 | Deadlock | 4 | 1 | 0.09 s |
| 01_callback_deadlock | aarch64 | Deadlock | 4 | 1 | 0.07 s |
| 02_two_processes | x86_64 | Deadlock | 28 | 1 | 0.26 s |
| 02_two_processes | aarch64 | Deadlock | 28 | 1 | 0.23 s |
| 03_priority_inversion | x86_64 | Priority inversion | 1 | 0 | 0.53 s |
| 03_priority_inversion | aarch64 | Priority inversion | 1 | 0 | 0.55 s |
| 04_lost_wakeup | x86_64 | Hang | 4 | 1 | 0.06 s |
| 04_lost_wakeup | aarch64 | Hang | 4 | 1 | 0.06 s |
| 05_unblock_pulse | x86_64 | Client waits for a reply that never comes | 1 | 0 | 0.04 s |
| 05_unblock_pulse | aarch64 | Client waits for a reply that never comes | 1 | 0 | 0.03 s |
| 06_unregistered_event | x86_64 | Event was never registered | 1 | 0 | 0.07 s |
| 06_unregistered_event | aarch64 | Event was never registered | 1 | 0 | 0.10 s |
| 07_lock_over_send | x86_64 | Deadlock | 1 | 0 | 0.05 s |
| 07_lock_over_send | aarch64 | Deadlock | 1 | 0 | 0.05 s |

## Does the search order matter?

Runs needed until the first failure, for the three bugs that the ordinary schedule hides. Random and PCT: median (worst) over 20 seeds, at most 2000 runs.

| Example | Repeating the ordinary schedule | Systematic | Random | PCT |
|---|---|---:|---:|---:|
| 01_callback_deadlock | never fails | 4 | 2 (10) | 2 (7) |
| 02_two_processes | never fails | 28 | 2 (12) | 2 (3) |
| 04_lost_wakeup | never fails | 4 | 2 (8) | 2 (7) |

On these small programs a random order meets the bug sooner than the systematic search. The systematic search is still the default, because it gives what a random one cannot: a statement of what was covered, and a first failure that already has few context switches.

## Speed and coverage of the repaired programs

| Example | Schedules | Kernel and libc steps | Schedules per second | Coverage |
|---|---:|---:|---:|---|
| 01_callback_deadlock | 2000 | 39706 | 300 | 1 CPU: up to 2 preemptions, 2 CPU: up to 2 preemptions |
| 02_two_processes | 2000 | 41567 | 184 | 1 CPU: up to 1 preemptions, 2 CPU: up to 1 preemptions |
| 03_priority_inversion | 232 | 9280 | 4 | 1 CPU: up to 2 preemptions, 2 CPU: up to 1 preemptions |
| 04_lost_wakeup | 2000 | 32272 | 341 | 1 CPU: up to 2 preemptions, 2 CPU: up to 2 preemptions |
| 05_unblock_pulse | 24 | 316 | 224 | every schedule |
| 06_unregistered_event | 96 | 1550 | 203 | every schedule |
| 07_lock_over_send | 12 | 210 | 130 | every schedule |

## A genuine QNX binary

`zstd -T2` from QNX's package repository, five threads, 63 kB of input.

| Target | Schedules | Distinct outputs | Scheduling decisions per run | Time per run |
|---|---:|---:|---:|---:|
| x86_64 | 100 | 1 | 199 | 151 ms |
| aarch64 | 100 | 1 | 199 | 125 ms |
