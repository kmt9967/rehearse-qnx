#ifndef NOTIFY_H
#define NOTIFY_H
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#define MSG_SUBSCRIBE (_IO_MAX + 1)
typedef struct { uint16_t type; struct sigevent event; } sub_t;
typedef union { uint16_t type; struct _pulse pulse; sub_t sub; } recv_t;
#endif
