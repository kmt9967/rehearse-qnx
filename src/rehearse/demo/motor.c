/*
 * A motor controller and a safety monitor, each with a channel.
 *
 * The monitor polls the motor for its speed.  The motor, when it sees a fault,
 * reports it to the monitor.  Both use MsgSend(), and both directions work in
 * every test on the bench.  When the two sends cross, the threads are
 * REPLY-/SEND-blocked on each other for ever.
 *
 * Build for a target:   qcc -Vgcc_ntoaarch64le -g motor.c -o motor
 * Build for rehearsal:  rehearse cc motor.c -o motor
 */
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/neutrino.h>

#define MSG_GET_SPEED 0x200
#define MSG_FAULT     0x201

typedef struct { uint16_t type; int32_t value; } msg_t;
typedef union { struct _pulse pulse; msg_t msg; } recv_t;

static int motor_chid, monitor_chid;

static void serve_one(int chid, int32_t answer)
{
    recv_t r;
    rcvid_t rcvid = MsgReceive(chid, &r, sizeof r, NULL);
    if (rcvid > 0) {
        msg_t reply = { r.msg.type, answer };
        MsgReply(rcvid, EOK, &reply, sizeof reply);
    }
}

static void *motor(void *arg)
{
    int monitor = ConnectAttach(0, 0, monitor_chid, _NTO_SIDE_CHANNEL, 0);
    int32_t temperature = 97;

    if (temperature > 90) {                         /* over-temperature */
        msg_t fault = { MSG_FAULT, temperature }, ack;
#ifdef FIXED
        /* A server must never wait for its client: notify with a pulse. */
        MsgSendPulse(monitor, -1, _PULSE_CODE_MINAVAIL, fault.value);
        (void)ack;
#else
        MsgSend(monitor, &fault, sizeof fault, &ack, sizeof ack);
#endif
    }
    serve_one(motor_chid, 1450);
    return NULL;
}

static void *monitor(void *arg)
{
    int motor = ConnectAttach(0, 0, motor_chid, _NTO_SIDE_CHANNEL, 0);

#ifndef FIXED
    recv_t early;                                   /* poll for a fault first */
    uint64_t wait_ns = 0;
    TimerTimeout(CLOCK_MONOTONIC, _NTO_TIMEOUT_RECEIVE, NULL, &wait_ns, NULL);
    rcvid_t id = MsgReceive(monitor_chid, &early, sizeof early, NULL);
    if (id > 0) {
        printf("monitor: motor fault, %d C\n", early.msg.value);
        MsgReply(id, EOK, NULL, 0);
    }
#endif
    msg_t ask = { MSG_GET_SPEED, 0 }, speed = { 0, 0 };
    MsgSend(motor, &ask, sizeof ask, &speed, sizeof speed);
    printf("monitor: motor speed %d rpm\n", speed.value);
#ifdef FIXED
    recv_t r;
    if (MsgReceive(monitor_chid, &r, sizeof r, NULL) == 0)
        printf("monitor: motor fault, %d C\n", r.pulse.value.sival_int);
#endif
    return NULL;
}

int main(void)
{
    pthread_t a, b;
    motor_chid = ChannelCreate(_NTO_CHF_PRIVATE);
    monitor_chid = ChannelCreate(_NTO_CHF_PRIVATE);
    pthread_create(&a, NULL, motor, NULL);
    pthread_create(&b, NULL, monitor, NULL);
    pthread_join(a, NULL);
    pthread_join(b, NULL);
    puts("shutdown complete");
    return EXIT_SUCCESS;
}
