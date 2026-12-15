/*
 * One-slot mailbox between a producer and a consumer.  The consumer waits on
 * the condition variable without checking whether the item is already there.
 * If the producer signals first, the signal reaches nobody and the consumer
 * sleeps for ever.
 */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>

static pthread_mutex_t slot_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t slot_full = PTHREAD_COND_INITIALIZER;
static int slot, full;

static void *consumer(void *arg)
{
    pthread_mutex_lock(&slot_lock);
#ifdef FIXED
    while (!full)
#endif
        pthread_cond_wait(&slot_full, &slot_lock);
    printf("consumer: got %d\n", slot);
    full = 0;
    pthread_mutex_unlock(&slot_lock);
    return NULL;
}

static void *producer(void *arg)
{
    pthread_mutex_lock(&slot_lock);
    slot = 7;
    full = 1;
    pthread_cond_signal(&slot_full);
    pthread_mutex_unlock(&slot_lock);
    return NULL;
}

int main(void)
{
    pthread_t c, p;
    pthread_create(&c, NULL, consumer, NULL);
    pthread_create(&p, NULL, producer, NULL);
    pthread_join(p, NULL);
    pthread_join(c, NULL);
    puts("done");
    return EXIT_SUCCESS;
}
