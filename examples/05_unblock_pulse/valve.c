/*
 * A client that "cannot hang", because it arms a 10 ms timeout before
 * MsgSend().  The server, created through name_attach(), has
 * _NTO_CHF_UNBLOCK set: when the timeout expires the kernel does not unblock
 * the client, it sends the server a _PULSE_CODE_UNBLOCK and leaves the
 * decision to it.  This server ignores pulses, so the client waits for ever.
 */
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#define MSG_OPEN_VALVE (_IO_MAX + 1)
typedef struct { uint16_t type; int32_t value; } msg_t;

static void *server(void *arg)
{
    name_attach_t *self = arg;
    union { uint16_t type; struct _pulse pulse; msg_t msg; } r;
    rcvid_t waiting = 0;

    for (;;) {
        rcvid_t rcvid = MsgReceive(self->chid, &r, sizeof r, NULL);
        if (rcvid == 0) {
#ifdef FIXED
            if (r.pulse.code == _PULSE_CODE_UNBLOCK) {
                MsgError(r.pulse.value.sival_int, ETIMEDOUT);
                waiting = 0;
            }
#endif
            continue;                                  /* ignore pulses */
        }
        waiting = rcvid;     /* reply later, when the valve reports "open" */
        (void)waiting;
    }
    return NULL;
}

int main(void)
{
    pthread_t tid;
    name_attach_t *self = name_attach(NULL, "valve", 0);
    pthread_create(&tid, NULL, server, self);

    int coid = name_open("valve", 0);
    msg_t open = { MSG_OPEN_VALVE, 3 };
    uint64_t limit = 10 * 1000000ull;
    struct sigevent ev;
    SIGEV_UNBLOCK_INIT(&ev);
    TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, &ev, &limit, NULL);
    if (MsgSend(coid, &open, sizeof open, NULL, 0) == -1 && errno == ETIMEDOUT)
        puts("client: valve did not answer in 10 ms, using the spare");
    exit(EXIT_SUCCESS);
}
