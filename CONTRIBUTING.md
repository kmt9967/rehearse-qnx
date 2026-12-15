# Contributing

The most useful thing you can do is run `conformance/conformance.c` on a real QNX 8.0 target and
tell us what it prints:

```console
qcc -Vgcc_ntox86_64 -o conformance conformance/conformance.c      # or -Vgcc_ntoaarch64le
```

If a check fails there, Rehearse models QNX wrongly. Please open an issue with the output and the
output of `uname -a`.

## Adding a library function

1. Find its page in the QNX 8.0 C Library Reference.
2. Add a handler to the fitting file in `src/rehearse/libc/`:

   ```python
   @api("sem_trywait", "p", visible=True, style="errno")
   def sem_trywait(c, p):
       return c.k.sem_trywait(c.t, semaphore(c.g, p))
   ```

   The signature has one letter per argument: `i` int, `u` unsigned, `l` 64-bit, `p` pointer,
   `d` double. `style` says how errors are returned: `errno` (-1 and `errno`), `pos` (the number
   itself), `neg` (its negative) or `null`. Set `visible=True` if another thread can notice the
   call.
3. Write a test in `tests/test_kernel.py`: a few lines of C and what they must print.

## Rules

- Do not add files from the QNX SDP, or anything copied from them.
- Do not let an unknown case return a guess. Set `c.m.unsupported` and say what is missing.
- Statements about QNX need a link to its documentation, or an entry under "Assumptions" in
  `docs/kernel-model.md`.
- `ruff check src tests scripts` and `pytest -n auto` must pass.
