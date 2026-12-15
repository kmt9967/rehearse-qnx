/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_SYS_IOMSG_H
#define _REHEARSE_SYS_IOMSG_H
#ifdef __cplusplus
extern "C" {
#endif
#define _IO_BASE 0x100
#define _IO_CONNECT _IO_BASE
#define _IO_MAX 0x1ff
#ifdef __cplusplus
}
#endif
#endif
