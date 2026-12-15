# Find and fix a QNX message-passing deadlock without a target

*QNX 8.0 · C · about 25 minutes · no QNX licence or hardware needed until the last step*

Two services on a vehicle computer ask each other a question at the same moment, and the screen
freezes. On your desk it never happens. In this codelab you will make it happen on purpose, see
exactly why, try the fix that everybody tries first, see that it does not work, and then repair the
design.

**You will learn to**

- explain what SEND-blocked and REPLY-blocked mean, and why two servers must not send to each other
- find a schedule in which compiled QNX programs deadlock, and replay it
- recognise a `sleep()` that hides a race instead of fixing it
- restore a *sending hierarchy*, and prove within the model that the deadlock is gone
- keep it gone with a check in CI

**You need**

- to read C, and to have heard of `MsgSend()`, `MsgReceive()` and `MsgReply()`
- Python 3.10 or later (we tested on Windows 11; Linux and macOS should work, but are untested)
- for step 8 only: QNX SDP 8.0 and a target or virtual machine

## 1. Set up

```console
git clone https://github.com/kmt9967/rehearse-qnx
cd rehearse-qnx
pip install -e ".[cc]"
cd examples/02_two_processes
```

Rehearse runs QNX programs on an emulated CPU and answers their kernel calls from a model of the
QNX 8.0 kernel. Because the model decides who runs next, it can try one order after another. The
`cc` extra brings a small C compiler, so you do not need the QNX SDP yet.

Compile the three programs:

```console
$ rehearse cc map.c -o map
$ rehearse cc navigation.c -o navigation
$ rehearse cc display.c -o display
```

## 2. Read the system

There are two servers and a client.

| Program | Role |
|---|---|
| `map` | knows the map tiles; redraws the screen around the vehicle |
| `navigation` | knows the position; when it starts, it asks `map` which tiles it needs |
| `display` | asks `map` for a redraw |

All questions go through one helper in `vehicle.h`. `MsgSend()` copies the question to the server and
**blocks the caller until the server replies**:

```c
static inline int32_t ask(int coid, uint16_t type, int32_t value)
{
    msg_t m = { type, value }, r = { 0, 0 };
    if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1) {
```

While it waits, the caller is *SEND-blocked* until the server has received the message, and
*REPLY-blocked* from then until the server answers.

Now look at the part of `map.c` that handles a redraw:

```c
            if (position == 0)           /* server -> server: the bug */
                position = ask(name_open("navigation", 0), MSG_POSITION, 0);
```

If the map service does not know the position yet, it asks navigation. Reasonable? Keep it in mind.

## 3. Run it once

```console
$ rehearse run map navigation display
navigation: 168 tiles loaded
map: redraw around tile 42
display: redraw requested
```

It works, and it works again. Each program starts after the one before it is up, like in a start
script with `waitfor`, and navigation gets its tiles before the display asks for anything. That is
the likely order on a target, too. Who would look for a bug here?

## 4. Try the other orders

```console
$ rehearse explore map navigation display --save deadlock.json --report report.html

DEADLOCK  map and navigation wait for each other

  > map/main                   SEND-blocked on navigation:ch1 (navigation), needs navigation/main
      in MsgSend()  vehicle.h:21, called from map.c:25
  > navigation/main            SEND-blocked on map:ch1 (map), needs map/main
      in MsgSend()  vehicle.h:21, called from navigation.c:12

  Schedule: 1 deviation from the ordinary one, on 1 CPU:
    step 6: display/main gets to name_open() display.c:6 before navigation/main goes on
```

After a few dozen schedules Rehearse has found one that hangs. Read it from the bottom:

1. *display gets to run before navigation goes on.* One context switch at an unlucky moment, for
   example because an interrupt handler took the CPU. Nothing more is needed.
2. So the redraw request reaches `map` before navigation has asked for its tiles. The position is
   still unknown, and `map` asks navigation (`map.c:25`).
3. Navigation is not listening. It is asking `map` for tiles (`navigation.c:12`).
4. Each is SEND-blocked on a server that will never call `MsgReceive()` again.

No timeout is armed, so this state lasts until somebody reboots the car.

Open `report.html`. The upper part shows the two blocked calls. The lower part is the schedule: one
line per thread, one dot per kernel call, curves for messages. Step through it with the arrow keys
and watch the two lines turn orange and stay orange.

The schedule is saved in `deadlock.json`. It replays the same way every time, on any computer:

```console
$ rehearse replay deadlock.json --trace
   4        3.1 us  navigation/main          name_open              navigation.c:7

DEADLOCK  map and navigation wait for each other
```

## 5. The fix that everybody tries first

"The display starts too early. Let it wait a moment." Change `display.c`:

<!-- file: display.c -->
```c
/* Display: asks the map service to redraw. */
#include "vehicle.h"
#include <unistd.h>

int main(void)
{
    usleep(100000);                      /* give navigation time to start */
    int map = name_open("map", 0);
    if (map == -1) {
        perror("display: name_open");
        return EXIT_FAILURE;
    }
    ask(map, MSG_START, 0);
    puts("display: redraw requested");
    return EXIT_SUCCESS;
}
```

```console
$ rehearse cc display.c -o display
$ rehearse explore map navigation display
NO FAILURE  348 schedules, 8122 kernel and libc steps
  Coverage: every schedule of the model was tried.
  Some threads only run in this order because of a sleep or a timeout. Add
  --jitter to find out what happens when the others are slower than that.
```

Every schedule passes. Is the bug gone? Read the third line of the result. The programs are only
safe *as long as navigation needs less than 100 ms*. A slow flash chip, a busier CPU or a bigger map,
and it does not. `--jitter` drops the belief that a sleep is always long enough:

```console
$ rehearse explore map navigation display --jitter
DEADLOCK  map and navigation wait for each other
```

The same two blocked calls. The sleep did not remove the deadlock. It made it rare, and a rare
deadlock is worse than a frequent one.

## 6. Fix the design

The [QNX System Architecture guide](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Robust.html)
gives the rule: two threads must never send to each other, and threads should be arranged in a
hierarchy in which messages only go up. Here that means: navigation may send to `map`, because
`map` is the server. `map` must not send to navigation.

But `map` needs the position! It already gets it. Navigation's request for tiles contains it, and
`map` stores it. So before the first request there is simply nothing to draw around, and the next
redraw will be right. Remove the question:

<!-- file: map.c -->
```c
/* Map service: serves tiles, and redraws the screen around the vehicle. */
#include "vehicle.h"

int main(void)
{
    name_attach_t *self = name_attach(NULL, "map", 0);
    if (self == NULL) {
        perror("map: name_attach");
        return EXIT_FAILURE;
    }
    int position = 0;                    /* 0: not known yet */
    for (;;) {
        recv_t r;
        rcvid_t rcvid = MsgReceive(self->chid, &r, sizeof r, NULL);
        if (rcvid == 0)                  /* pulse: a client disconnected */
            continue;
        if (r.type == MSG_ROUTE) {       /* navigation asks for tiles */
            position = r.msg.value;
            msg_t tiles = { MSG_ROUTE, position * 4 };
            MsgReply(rcvid, EOK, &tiles, sizeof tiles);
            printf("map: redraw around tile %d\n", position);
        } else {                         /* the display asks for a redraw */
            MsgReply(rcvid, EOK, NULL, 0);
            if (position != 0)
                printf("map: redraw around tile %d\n", position);
        }
    }
}
```

Take the sleep out again, since it has no purpose any more:

<!-- file: display.c -->
```c
/* Display: asks the map service to redraw. */
#include "vehicle.h"

int main(void)
{
    int map = name_open("map", 0);
    if (map == -1) {
        perror("display: name_open");
        return EXIT_FAILURE;
    }
    ask(map, MSG_START, 0);
    puts("display: redraw requested");
    return EXIT_SUCCESS;
}
```

And rehearse, this time with jitter from the beginning. `--exhaustive` skips the clever ordering and
simply tries everything, which takes about a minute here:

```console
$ rehearse cc map.c -o map
$ rehearse cc display.c -o display
$ rehearse replay deadlock.json
NO FAILURE  this schedule now finishes normally
$ rehearse explore map navigation display --jitter --exhaustive
NO FAILURE  3756 schedules, 76992 kernel and libc steps
  Coverage: every schedule of the model was tried.
```

Compare this with step 5. There, every schedule passed *as long as the sleep was long enough*. Here,
every schedule passes, full stop. No order of these kernel calls leads to a deadlock.

> **If the server has real news for a client**, use a pulse. `MsgSendPulse()` and
> `MsgDeliverEvent()` do not block, so they may go down the hierarchy. The client receives the pulse
> and then sends a message to fetch the data.
> [Example 01](https://github.com/kmt9967/rehearse-qnx/tree/main/examples/01_callback_deadlock)
> does exactly this, and
> [example 06](https://github.com/kmt9967/rehearse-qnx/tree/main/examples/06_unregistered_event)
> shows the step that QNX 8.0 added: the client has to register the event first.

## 7. Keep it fixed

`rehearse explore` ends with status 1 when it finds something, so a CI job needs no extra logic. On
GitHub Actions it also prints annotations that mark the blocked lines:

```yaml
- run: pip install "rehearse-qnx[cc] @ git+https://github.com/kmt9967/rehearse-qnx"
- run: |
    for p in map navigation display; do rehearse cc $p.c -o $p; done
    rehearse explore map navigation display --jitter --report report.html
```

## 8. On QNX

The programs use nothing but QNX APIs. With QNX SDP 8.0, build them for your target. Rehearse accepts
these files too:

```console
qcc -Vgcc_ntoaarch64le -g -o map map.c
qcc -Vgcc_ntoaarch64le -g -o navigation navigation.c
qcc -Vgcc_ntoaarch64le -g -o display display.c
rehearse explore map navigation display --jitter
```

On the target, start them with

```console
map & waitfor /dev/name/local/map
navigation & waitfor /dev/name/local/navigation
display
```

To see the deadlock there with the original files, put `sleep(1);` right before navigation's `ask()`
and look at the blocked states with `pidin`. *(We did not have a target. This step follows the QNX
documentation and has not been run by us. All the other steps have: a test in the repository runs
each command on this page and compares the output.)*

## Troubleshooting

| You see | Reason and remedy |
|---|---|
| `rehearse: command not found` | The Python scripts directory is not on your `PATH`. Use `python -m rehearse.cli` instead |
| `No module named ziglang` | Install with the extra: `pip install -e ".[cc]"` |
| `NOT SUPPORTED  ... calls foo()` | The model does not know `foo()`. `rehearse check PROG` lists all such calls. It never counts as a pass |
| Line numbers are missing | The program was built without `-g`, or stripped |
| `display: name_open: No such file or directory` | The client started before the server. List the servers first, or you used `--race-start` |
| Exit status 3 | All runs reached the step limit. Raise it with `--max-steps`, or let the program end sooner |

## What to remember

A deadlock is a property of the design, and a test run shows only one path through it. Three habits
help: draw the arrows of "who sends to whom" and keep them acyclic, notify with pulses, and never
let a `sleep()` stand in for an order that you can enforce.

**Exercise.** [Example 05](https://github.com/kmt9967/rehearse-qnx/tree/main/examples/05_unblock_pulse)
has a client that arms a timeout with `TimerTimeout()` and still hangs for ever. Find out why with
`rehearse explore`, then read about `_NTO_CHF_UNBLOCK` in
[ChannelCreate()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/channelcreate.html).

**References in the QNX 8.0 documentation**

- [Synchronous message passing](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Sync_messaging.html)
- [Robust implementations with Send/Receive/Reply](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Robust.html)
- [MsgSend()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsend.html),
  [MsgSendPulse()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsendpulse.html),
  [name_attach()](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_attach.html)
