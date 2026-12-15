/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_SYS_DISPATCH_H
#define _REHEARSE_SYS_DISPATCH_H
#include <sys/neutrino.h>
#include <sys/iomsg.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct _dispatch dispatch_t;
typedef struct _name_attach { dispatch_t *dpp; int chid, mntid; int zero[2]; } name_attach_t;
#define NAME_FLAG_ATTACH_GLOBAL 0x2
name_attach_t *name_attach(dispatch_t *dpp, const char *path, unsigned flags);
int name_detach(name_attach_t *attach, unsigned flags);
int name_open(const char *name, int flags);
int name_close(int coid);
#ifdef __cplusplus
}
#endif
#endif
