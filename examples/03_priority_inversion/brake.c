/*
 * A brake controller (priority 30) asks a sensor server (priority 10) for the
 * wheel speed.  QNX normally prevents priority inversion here: the server
 * inherits its client's priority when it receives the message.  This channel
 * was created with _NTO_CHF_FIXED_PRIORITY, which switches that off, so a
 * logger at priority 20 keeps the server, and with it the brakes, waiting.
 */
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/neutrino.h>

#ifdef FIXED
#define CHANNEL_FLAGS _NTO_CHF_PRIVATE
#else
#define CHANNEL_FLAGS (_NTO_CHF_PRIVATE | _NTO_CHF_FIXED_PRIORITY)
#endif

typedef struct { uint16_t type; int32_t value; } msg_t;
static int chid;
static volatile unsigned sink;

static void spin(unsigned n)
{
    while (n--) {
        sink += n; sink ^= n << 3; sink += n >> 5; sink ^= n << 7;
        sink += n; sink ^= n << 3; sink += n >> 5; sink ^= n << 7;
    }
}

static void *sensor(void *arg)
{
    union { struct _pulse pulse; msg_t msg; } r;
    for (int i = 0; i < 3; i++) {
        rcvid_t rcvid = MsgReceive(chid, &r, sizeof r, NULL);
        spin(4000);                                    /* filter the sample */
        msg_t speed = { 1, 88 };
        MsgReply(rcvid, EOK, &speed, sizeof speed);
    }
    return NULL;
}

static void *logger(void *arg)
{
    struct timespec t = { 0, 2000000 };
    nanosleep(&t, NULL);
    spin(150000);                                      /* compress a log file */
    return NULL;
}

static void *brake(void *arg)
{
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    for (int i = 0; i < 3; i++) {
        struct timespec t = { 0, 1950000 };
        msg_t ask = { 1, 0 }, speed;
        nanosleep(&t, NULL);
        MsgSend(coid, &ask, sizeof ask, &speed, sizeof speed);
    }
    puts("brake: done");
    return NULL;
}

static pthread_t start(void *(*fn)(void *), int prio)
{
    pthread_attr_t attr;
    struct sched_param param = { .sched_priority = prio };
    pthread_t tid;
    pthread_attr_init(&attr);
    pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&attr, SCHED_RR);
    pthread_attr_setschedparam(&attr, &param);
    pthread_create(&tid, &attr, fn, NULL);
    return tid;
}

int main(void)
{
    chid = ChannelCreate(CHANNEL_FLAGS);
    pthread_t a = start(sensor, 10), b = start(logger, 20), c = start(brake, 30);
    pthread_join(a, NULL);
    pthread_join(b, NULL);
    pthread_join(c, NULL);
    return EXIT_SUCCESS;
}
