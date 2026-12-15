/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_TIME_H
#define _REHEARSE_TIME_H
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
#define CLOCK_REALTIME 0
#define CLOCK_MONOTONIC 2
#define CLOCKS_PER_SEC 1000000L
#define TIMER_ABSTIME 0x80000000
struct timespec { time_t tv_sec; long tv_nsec; };
struct itimerspec { struct timespec it_value, it_interval; };
struct sigevent;
time_t time(time_t *);
int nanosleep(const struct timespec *, struct timespec *);
int clock_gettime(clockid_t, struct timespec *);
int clock_nanosleep(clockid_t, int, const struct timespec *, struct timespec *);
int timer_create(clockid_t, struct sigevent *, timer_t *);
int timer_settime(timer_t, int, const struct itimerspec *, struct itimerspec *);
int timer_delete(timer_t);
int timer_getoverrun(timer_t);
int timer_timeout(clockid_t, int, const struct sigevent *, const struct timespec *,
                  struct timespec *);
#ifdef __cplusplus
}
#endif
#endif
