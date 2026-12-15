/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_SIGNAL_H
#define _REHEARSE_SIGNAL_H
#include <sys/siginfo.h>
#ifdef __cplusplus
extern "C" {
#endif
#define SIGINT 2
#define SIGUSR1 16
#define SIGUSR2 17
#define SIGTERM 15
#define SIG_DFL ((void (*)(int))0)
#define SIG_IGN ((void (*)(int))1)
typedef struct { unsigned long __val; } sigset_t;
void (*signal(int, void (*)(int)))(int);
int raise(int);
int kill(pid_t, int);
int sigemptyset(sigset_t *);
int sigaddset(sigset_t *, int);
#ifdef __cplusplus
}
#endif
#endif
