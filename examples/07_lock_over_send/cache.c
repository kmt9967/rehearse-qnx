/*
 * A mutex held across MsgSend().  The client locks the cache and asks the
 * storage server to refill it; the server locks the same cache to write the
 * result.  Neither a mutex tool nor an IPC tool sees the whole cycle: one edge
 * is a mutex, the other a message.
 */
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/neutrino.h>

typedef struct { uint16_t type; int32_t value; } msg_t;
static pthread_mutex_t cache_lock = PTHREAD_MUTEX_INITIALIZER;
static int chid, cache = -1;

static void *storage(void *arg)
{
    union { struct _pulse pulse; msg_t msg; } r;
    rcvid_t rcvid = MsgReceive(chid, &r, sizeof r, NULL);
    pthread_mutex_lock(&cache_lock);
    cache = r.msg.value * 2;
    pthread_mutex_unlock(&cache_lock);
    MsgReply(rcvid, EOK, NULL, 0);
    return NULL;
}

int main(void)
{
    pthread_t tid;
    chid = ChannelCreate(_NTO_CHF_PRIVATE);
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    pthread_create(&tid, NULL, storage, NULL);

    msg_t refill = { 1, 21 };
    pthread_mutex_lock(&cache_lock);
    int miss = cache < 0;
#ifdef FIXED
    pthread_mutex_unlock(&cache_lock);
#endif
    if (miss)
        MsgSend(coid, &refill, sizeof refill, NULL, 0);
#ifdef FIXED
    pthread_mutex_lock(&cache_lock);
#endif
    printf("cache: %d\n", cache);
    pthread_mutex_unlock(&cache_lock);
    pthread_join(tid, NULL);
    return EXIT_SUCCESS;
}
