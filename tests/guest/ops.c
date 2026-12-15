/*
 * An interpreter for tiny concurrent programs, used by the differential test.
 * Every argument is the script of one thread:
 *
 *   L0 U0      lock and unlock mutex 0          W01  wait on condvar 0, mutex 1
 *   P0 D0      sem_post, sem_wait               G0 B0  signal, broadcast
 *   S0 R0 A    send, receive, reply             !0   pulse
 */
#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/neutrino.h>

#define N 4
static pthread_mutex_t m[N];
static pthread_cond_t cv[N];
static sem_t sem[N];
static int chid[N], coid[N];

static void *interpret(void *arg)
{
    rcvid_t rcvid = 0;
    for (const char *s = arg; *s; s++) {
        int i = s[1] - '0';
        union { struct _pulse pulse; int32_t word; } buf;
        int32_t word = 1;
        switch (*s) {
        case 'L': pthread_mutex_lock(&m[i]); s++; break;
        case 'U': pthread_mutex_unlock(&m[i]); s++; break;
        case 'W': pthread_cond_wait(&cv[i], &m[s[2] - '0']); s += 2; break;
        case 'G': pthread_cond_signal(&cv[i]); s++; break;
        case 'B': pthread_cond_broadcast(&cv[i]); s++; break;
        case 'P': sem_post(&sem[i]); s++; break;
        case 'D': sem_wait(&sem[i]); s++; break;
        case 'S': MsgSend(coid[i], &word, sizeof word, &word, sizeof word); s++; break;
        case 'R': rcvid = MsgReceive(chid[i], &buf, sizeof buf, NULL); s++; break;
        case 'A': if (rcvid > 0) MsgReply(rcvid, EOK, &word, sizeof word); rcvid = 0; break;
        case '!': MsgSendPulse(coid[i], -1, _PULSE_CODE_MINAVAIL, 0); s++; break;
        }
    }
    return NULL;
}

int main(int argc, char **argv)
{
    pthread_t tid[8];
    for (int i = 0; i < N; i++) {
        pthread_mutex_init(&m[i], NULL);
        pthread_cond_init(&cv[i], NULL);
        sem_init(&sem[i], 0, 0);
        chid[i] = ChannelCreate(_NTO_CHF_PRIVATE);
        coid[i] = ConnectAttach(0, 0, chid[i], _NTO_SIDE_CHANNEL, 0);
    }
    for (int i = 1; i < argc; i++)
        pthread_create(&tid[i], NULL, interpret, argv[i]);
    for (int i = 1; i < argc; i++)
        pthread_join(tid[i], NULL);
    return EXIT_SUCCESS;
}
