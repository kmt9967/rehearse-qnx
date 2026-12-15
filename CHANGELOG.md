# Changelog

## 1.0.0 (2026-12-15)

First release, written for the QNX Global Hackathon 2026.

- Runs QNX 8.0 ELF programs for x86_64 and AArch64 on the development computer (tested on
  Windows 11).
- Model of QNX message passing, pulses, names, registered events, timers, timeouts, priority
  inheritance and the POSIX synchronisation objects: 425 library functions.
- Schedule search: ordinary, systematic with growing preemption bounds, complete for small
  programs, randomised for large ones. Optional timer jitter.
- Finds deadlocks within and between processes, hangs, abandoned clients, priority inversion and
  16 kinds of API misuse, each with an explanation and a link to the QNX documentation.
- Shrinks failing schedules and replays them exactly.
- Visual report in one offline HTML file, JSON output, GitHub Actions annotations.
- `rehearse cc` compiles C with `qcc`, or without the SDP through clean-room headers.
