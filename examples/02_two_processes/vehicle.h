/* Message contract shared by the navigation and map services. */
#ifndef VEHICLE_H
#define VEHICLE_H
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#define MSG_ROUTE    (_IO_MAX + 1)   /* navigation -> map: which tiles? */
#define MSG_POSITION (_IO_MAX + 2)   /* map -> navigation: where are we? */
#define MSG_START    (_IO_MAX + 3)

typedef struct { uint16_t type; int32_t value; } msg_t;
typedef union { uint16_t type; struct _pulse pulse; msg_t msg; } recv_t;

static inline int32_t ask(int coid, uint16_t type, int32_t value)
{
    msg_t m = { type, value }, r = { 0, 0 };
    if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1) {
        perror("MsgSend");
        exit(EXIT_FAILURE);
    }
    return r.value;
}
#endif
