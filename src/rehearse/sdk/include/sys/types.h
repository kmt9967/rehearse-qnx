/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_SYS_TYPES_H
#define _REHEARSE_SYS_TYPES_H
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef int pid_t;
typedef long ssize_t;
typedef long off_t;
typedef long time_t;
typedef int clockid_t;
typedef int timer_t;
typedef unsigned mode_t;
typedef int uid_t;
typedef int gid_t;
typedef int suseconds_t;
typedef unsigned useconds_t;
typedef int rcvid_t;
typedef int pthread_t;
typedef struct { unsigned __u, __owner; } sync_t;
typedef sync_t pthread_mutex_t, pthread_cond_t, pthread_rwlock_t, pthread_barrier_t;
typedef sync_t pthread_spinlock_t, sem_t, pthread_once_t;
typedef int pthread_key_t;
typedef struct { int __protocol, __flags, __prioceiling, __clockid, __count, __reserved[3]; }
    pthread_mutexattr_t, pthread_condattr_t, pthread_rwlockattr_t, pthread_barrierattr_t;
typedef struct { long __data1; unsigned char __data2[96]; } pthread_attr_t;
#ifdef __cplusplus
}
#endif
#endif
