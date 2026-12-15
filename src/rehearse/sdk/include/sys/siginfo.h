/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_SYS_SIGINFO_H
#define _REHEARSE_SYS_SIGINFO_H
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
union sigval { int sival_int; void *sival_ptr; long sival_long; unsigned long sival_ulong; };
struct sigevent {
    int sigev_notify;
    union {
        int __sigev_signo, __sigev_coid, __sigev_id;
        void (*__sigev_notify_function)(union sigval);
        volatile unsigned *__sigev_addr;
        unsigned __sigev_handle;
    } __sigev_un1;
    union sigval sigev_value;
    union {
        struct { short __sigev_code, __sigev_priority; } __st;
        pthread_attr_t *__sigev_notify_attributes;
        int __sigev_memop;
    } __sigev_un2;
};
#define sigev_signo __sigev_un1.__sigev_signo
#define sigev_coid __sigev_un1.__sigev_coid
#define sigev_code __sigev_un2.__st.__sigev_code
#define sigev_priority __sigev_un2.__st.__sigev_priority
#define SIGEV_NONE 0
#define SIGEV_SIGNAL 1
#define SIGEV_PULSE 4
#define SIGEV_UNBLOCK 5
#define SIGEV_SEM 9
#define SIGEV_PULSE_PRIO_INHERIT (-1)
#define SIGEV_GET_TYPE(e) ((e)->sigev_notify & 0xf)
#define SIGEV_SET_TYPE(e, t) ((e)->sigev_notify = (t))
#define SIGEV_NONE_INIT(e) ((e)->sigev_notify = SIGEV_NONE)
#define SIGEV_UNBLOCK_INIT(e) ((e)->sigev_notify = SIGEV_UNBLOCK)
#define SIGEV_PULSE_INIT(e, coid, prio, code, val) \
    ((e)->sigev_notify = SIGEV_PULSE, (e)->sigev_coid = (coid), \
     (e)->sigev_value.sival_long = (long)(val), (e)->sigev_code = (code), \
     (e)->sigev_priority = (prio))
#define SIGEV_PULSE_INT_INIT SIGEV_PULSE_INIT
#define SIGEV_PULSE_PTR_INIT SIGEV_PULSE_INIT
#define SIGEV_SEM_INIT(e, s) \
    ((e)->sigev_notify = SIGEV_SEM, (e)->__sigev_un1.__sigev_addr = (volatile unsigned *)(s))
#ifdef __cplusplus
}
#endif
#endif
