/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_SYS_WAIT_H
#define _REHEARSE_SYS_WAIT_H
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
pid_t waitpid(pid_t, int *, int);
#define WEXITSTATUS(s) (((s) >> 8) & 0xff)
#ifdef __cplusplus
}
#endif
#endif
