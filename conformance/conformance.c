/*
 * Documented behaviour of the QNX 8.0 kernel calls that Rehearse models,
 * written as a program that checks itself.  It runs under Rehearse:
 *
 *     rehearse cc conformance/conformance.c -o conformance && rehearse run conformance
 *
 * and, because it uses nothing but QNX APIs, on a QNX 8.0 target:
 *
 *     qcc -Vgcc_ntox86_64 -o conformance conformance/conformance.c
 *
 * Each check names the page of the QNX C Library Reference it comes from.
 */
#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <time.h>
#include <unistd.h>

static int failures, checks;

#define CHECK(page, cond) do {                                              \
        checks++;                                                           \
        if (!(cond)) {                                                      \
            failures++;                                                     \
            printf("FAIL %s, line %d: %s (errno %d)\n", page, __LINE__, #cond, errno); \
        }                                                                   \
    } while (0)

typedef struct { uint16_t type; char text[30]; } msg_t;
typedef union { struct _pulse pulse; msg_t msg; } recv_t;

static pthread_t spawn(void *(*fn)(void *), void *arg, int prio)
{
    pthread_attr_t a;
    struct sched_param p;
    pthread_t t;
    memset(&p, 0, sizeof p);
    p.sched_priority = prio;
    pthread_attr_init(&a);
    pthread_attr_setinheritsched(&a, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&a, SCHED_RR);
    pthread_attr_setschedparam(&a, &p);
    if (pthread_create(&t, &a, fn, arg) != EOK) {
        puts("FAIL cannot create a thread");
        exit(EXIT_FAILURE);
    }
    return t;
}

static int my_priority(void)
{
    int policy;
    struct sched_param p;
    pthread_getschedparam(pthread_self(), &policy, &p);
    return p.sched_curpriority;
}

static void pause_ms(int ms)
{
    struct timespec t = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&t, NULL);
}

static void arm(int flags, uint64_t ns)
{
    struct sigevent unblock;
    SIGEV_UNBLOCK_INIT(&unblock);
    TimerTimeout(CLOCK_MONOTONIC, flags, &unblock, &ns, NULL);
}

/* ------------------------------------------------------------- messages */
static int chid;

static void *echo_server(void *arg)
{
    recv_t r;
    struct _msg_info info;
    (void)arg;
    rcvid_t rcvid = MsgReceive(chid, &r, sizeof r, &info);
    CHECK("MsgReceive", rcvid > 0);
    CHECK("MsgInfo", info.pid == getpid());
    CHECK("MsgInfo", info.srcmsglen == sizeof(msg_t));
    r.msg.text[0] = 'H';
    CHECK("MsgReply", MsgReply(rcvid, 7, &r.msg, sizeof r.msg) == 0);
    CHECK("MsgReply", MsgReply(rcvid, 7, &r.msg, sizeof r.msg) == -1 && errno == ESRCH);

    rcvid = MsgReceive(chid, &r, sizeof r, NULL);
    CHECK("MsgError", MsgError(rcvid, EPERM) == 0);

    rcvid = MsgReceive(chid, &r, 8, NULL);                 /* short buffer, message */
    CHECK("MsgRead", MsgRead(rcvid, &r, sizeof r, 0) == sizeof(msg_t));
    MsgReply(rcvid, EOK, "four", 4);
    return NULL;
}

static void messages(void)
{
    chid = ChannelCreate(_NTO_CHF_PRIVATE);
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    CHECK("ConnectAttach", coid >= _NTO_SIDE_CHANNEL);
    pthread_t s = spawn(echo_server, NULL, 10);
    msg_t out = { 1, "hello" }, in;
    memset(&in, 0, sizeof in);
    CHECK("MsgSend", MsgSend(coid, &out, sizeof out, &in, sizeof in) == 7);
    CHECK("MsgReply", strcmp(in.text, "Hello") == 0);
    CHECK("MsgError", MsgSend(coid, &out, sizeof out, &in, sizeof in) == -1 && errno == EPERM);
    memset(&in, 0, sizeof in);
    CHECK("MsgSend", MsgSend(coid, &out, sizeof out, &in, sizeof in) == EOK);
    CHECK("MsgReply", memcmp(&in, "four", 4) == 0 && in.text[4] == 0);
    pthread_join(s, NULL);
    CHECK("ConnectDetach", ConnectDetach(coid) == 0);
    CHECK("MsgSend", MsgSend(coid, &out, sizeof out, &in, sizeof in) == -1 && errno == EBADF);
    CHECK("ChannelDestroy", ChannelDestroy(chid) == 0);
    CHECK("ChannelDestroy", ChannelDestroy(chid) == -1 && errno == EINVAL);
}

/* --------------------------------------------------------------- pulses */
static void pulses(void)
{
    recv_t r;
    chid = ChannelCreate(_NTO_CHF_PRIVATE);
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    CHECK("MsgSendPulse", MsgSendPulse(coid, 5, _PULSE_CODE_MINAVAIL, 1) == 0);
    CHECK("MsgSendPulse", MsgSendPulse(coid, 20, _PULSE_CODE_MINAVAIL + 1, 2) == 0);
    CHECK("MsgSendPulse", MsgSendPulse(coid, 5, _PULSE_CODE_MINAVAIL, 3) == 0);
    CHECK("MsgReceive", MsgReceive(chid, &r, sizeof r, NULL) == 0);
    CHECK("MsgReceive", r.pulse.value.sival_int == 2);     /* highest priority first */
    CHECK("MsgReceivePulse", MsgReceivePulse(chid, &r, sizeof r, NULL) == 0);
    CHECK("MsgReceivePulse", r.pulse.value.sival_int == 1 && r.pulse.code == _PULSE_CODE_MINAVAIL);
    errno = 0;
    CHECK("MsgReceive", MsgReceive(chid, &r, 4, NULL) == -1 && errno == EFAULT);
}

/* ------------------------------------------------- priority inheritance */
static int server_prio[3];

static void *prio_server(void *arg)
{
    recv_t r;
    (void)arg;
    for (int i = 0; i < 2; i++) {
        rcvid_t rcvid = MsgReceive(chid, &r, sizeof r, NULL);
        server_prio[i] = my_priority();
        MsgReply(rcvid, EOK, NULL, 0);
    }
    return NULL;
}

static void *prio_client(void *arg)
{
    msg_t m = { 1, "" };
    MsgSend(*(int *)arg, &m, sizeof m, NULL, 0);
    return NULL;
}

static void inheritance(void)
{
    static const unsigned flags[2] = { _NTO_CHF_PRIVATE,
                                       _NTO_CHF_PRIVATE | _NTO_CHF_FIXED_PRIORITY };
    for (int i = 0; i < 2; i++) {
        chid = ChannelCreate(flags[i]);
        int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
        pthread_t s = spawn(prio_server, NULL, 8);
        pause_ms(1);
        pthread_t c = spawn(prio_client, &coid, 15);
        pthread_join(c, NULL);
        c = spawn(prio_client, &coid, 12);
        pthread_join(c, NULL);
        pthread_join(s, NULL);
        CHECK("ChannelCreate", server_prio[0] == (i ? 8 : 15));
        CHECK("ChannelCreate", server_prio[1] == (i ? 8 : 12));
    }
}

/* -------------------------------------------------------------- timeouts */
static void *late_server(void *arg)
{
    recv_t r;
    rcvid_t rcvid = MsgReceive(chid, &r, sizeof r, NULL);
    pause_ms(20);
    if (arg) {                       /* channel with _NTO_CHF_UNBLOCK: we are told */
        recv_t p;
        CHECK("ChannelCreate", MsgReceive(chid, &p, sizeof p, NULL) == 0);
        CHECK("ChannelCreate", p.pulse.code == _PULSE_CODE_UNBLOCK);
    }
    MsgReply(rcvid, 3, NULL, 0);
    return NULL;
}

static void timeouts(void)
{
    msg_t m = { 1, "" };
    recv_t r;
    chid = ChannelCreate(_NTO_CHF_PRIVATE);
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    arm(_NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, 1000000);
    CHECK("TimerTimeout", MsgSend(coid, &m, sizeof m, NULL, 0) == -1 && errno == ETIMEDOUT);
    arm(_NTO_TIMEOUT_RECEIVE, 1000000);
    CHECK("TimerTimeout", MsgReceive(chid, &r, sizeof r, NULL) == -1 && errno == ETIMEDOUT);
    pthread_t s = spawn(late_server, NULL, 10);
    arm(_NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, 1000000);
    CHECK("TimerTimeout", MsgSend(coid, &m, sizeof m, NULL, 0) == -1 && errno == ETIMEDOUT);
    pthread_join(s, NULL);

    chid = ChannelCreate(_NTO_CHF_PRIVATE | _NTO_CHF_UNBLOCK);
    coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    s = spawn(late_server, "", 10);
    arm(_NTO_TIMEOUT_SEND | _NTO_TIMEOUT_REPLY, 1000000);
    CHECK("ChannelCreate", MsgSend(coid, &m, sizeof m, NULL, 0) == 3);
    pthread_join(s, NULL);
}

/* --------------------------------------------------------------- mutexes */
static pthread_mutex_t mtx = PTHREAD_MUTEX_INITIALIZER;
static int foreign_unlock, foreign_try, owner_prio;

static void *not_owner(void *arg)
{
    (void)arg;
    foreign_unlock = pthread_mutex_unlock(&mtx);
    foreign_try = pthread_mutex_trylock(&mtx);
    return NULL;
}

static void *low_owner(void *arg)
{
    (void)arg;
    pthread_mutex_lock(&mtx);
    pause_ms(5);
    owner_prio = my_priority();
    pthread_mutex_unlock(&mtx);
    return NULL;
}

static void *high_waiter(void *arg)
{
    (void)arg;
    pthread_mutex_lock(&mtx);
    pthread_mutex_unlock(&mtx);
    return NULL;
}

static void mutexes(void)
{
    CHECK("pthread_mutex_lock", pthread_mutex_lock(&mtx) == EOK);
    CHECK("pthread_mutex_lock", pthread_mutex_lock(&mtx) == EDEADLK);
    pthread_join(spawn(not_owner, NULL, 10), NULL);
    CHECK("pthread_mutex_unlock", foreign_unlock == EPERM);
    CHECK("pthread_mutex_trylock", foreign_try == EBUSY);
    CHECK("pthread_mutex_unlock", pthread_mutex_unlock(&mtx) == EOK);
    CHECK("pthread_mutex_unlock", pthread_mutex_unlock(&mtx) == EPERM);

    pthread_mutexattr_t a;
    pthread_mutex_t r;
    pthread_mutexattr_init(&a);
    pthread_mutexattr_settype(&a, PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_init(&r, &a);
    CHECK("pthread_mutexattr_settype", pthread_mutex_lock(&r) == EOK);
    CHECK("pthread_mutexattr_settype", pthread_mutex_lock(&r) == EOK);
    CHECK("pthread_mutexattr_settype", pthread_mutex_unlock(&r) == EOK);
    CHECK("pthread_mutexattr_settype", pthread_mutex_unlock(&r) == EOK);

    pthread_t low = spawn(low_owner, NULL, 7);
    pause_ms(1);
    pthread_t high = spawn(high_waiter, NULL, 18);
    pthread_join(low, NULL);
    pthread_join(high, NULL);
    CHECK("pthread_mutexattr_setprotocol", owner_prio == 18);
}

/* ------------------------------------ condition variables and semaphores */
static void waiting(void)
{
    pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
    struct timespec t;
    pthread_mutex_lock(&mtx);
    pthread_cond_signal(&cv);                      /* nobody waits: forgotten */
    clock_gettime(CLOCK_REALTIME, &t);
    t.tv_nsec += 1000000;
    if (t.tv_nsec >= 1000000000) { t.tv_nsec -= 1000000000; t.tv_sec++; }
    CHECK("pthread_cond_timedwait", pthread_cond_timedwait(&cv, &mtx, &t) == ETIMEDOUT);
    CHECK("pthread_cond_timedwait", pthread_mutex_unlock(&mtx) == EOK);  /* we own it again */

    sem_t s;
    int v = -1;
    CHECK("sem_init", sem_init(&s, 0, 1) == 0);
    sem_post(&s);                                  /* remembered */
    CHECK("sem_getvalue", sem_getvalue(&s, &v) == 0 && v == 2);
    CHECK("sem_trywait", sem_trywait(&s) == 0 && sem_trywait(&s) == 0);
    CHECK("sem_trywait", sem_trywait(&s) == -1 && errno == EAGAIN);
}

/* ---------------------------------------------------- names, events, time */
static void names_and_events(void)
{
    recv_t r;
    name_attach_t *att = name_attach(NULL, "rehearse_conformance", 0);
    CHECK("name_attach", att != NULL);
    CHECK("name_attach", name_attach(NULL, "rehearse_conformance", 0) == NULL);
    CHECK("name_open", name_open("rehearse_no_such_name", 0) == -1 && errno == ENOENT);
    if (att == NULL)
        return;
    int coid = name_open("rehearse_conformance", 0);
    CHECK("name_open", coid != -1);
    MsgSendPulse(coid, -1, _PULSE_CODE_MINAVAIL + 5, 99);
    CHECK("name_open", MsgReceivePulse(att->chid, &r, sizeof r, NULL) == 0
                       && r.pulse.value.sival_int == 99);

    int self = ConnectAttach(0, 0, att->chid, _NTO_SIDE_CHANNEL, 0);
    struct sigevent ev;
    timer_t timer;
    SIGEV_PULSE_INIT(&ev, self, 10, _PULSE_CODE_MINAVAIL + 6, 42);
    CHECK("timer_create", timer_create(CLOCK_MONOTONIC, &ev, &timer) == 0);
    struct itimerspec when = { .it_value = { 0, 3000000 }, .it_interval = { 0, 2000000 } };
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    CHECK("timer_settime", timer_settime(timer, 0, &when, NULL) == 0);
    for (int i = 0; i < 3; i++)
        CHECK("timer_settime", MsgReceivePulse(att->chid, &r, sizeof r, NULL) == 0
                               && r.pulse.value.sival_int == 42);
    clock_gettime(CLOCK_MONOTONIC, &b);
    int64_t ns = (b.tv_sec - a.tv_sec) * 1000000000LL + b.tv_nsec - a.tv_nsec;
    CHECK("timer_settime", ns >= 7000000);         /* 3 ms, then twice 2 ms */
    CHECK("timer_delete", timer_delete(timer) == 0);
    CHECK("name_detach", name_detach(att, 0) == 0);
}

int main(void)
{
    messages();
    pulses();
    inheritance();
    timeouts();
    mutexes();
    waiting();
    names_and_events();
    printf("%d of %d checks passed\n", checks - failures, checks);
    return failures ? EXIT_FAILURE : EXIT_SUCCESS;
}
