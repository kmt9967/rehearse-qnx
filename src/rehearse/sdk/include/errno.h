/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_ERRNO_H
#define _REHEARSE_ERRNO_H
#ifdef __cplusplus
extern "C" {
#endif
int *__get_errno_ptr(void);
#define errno (*__get_errno_ptr())
#define EOK 0
#define EPERM 1
#define ENOENT 2
#define ESRCH 3
#define EINTR 4
#define EIO 5
#define ENXIO 6
#define EBADF 9
#define EAGAIN 11
#define ENOMEM 12
#define EACCES 13
#define EFAULT 14
#define EBUSY 16
#define EEXIST 17
#define ENODEV 19
#define EINVAL 22
#define ERANGE 34
#define EDEADLK 45
#define ENOTSUP 48
#define EOWNERDEAD 58
#define ENOSYS 89
#define EMSGSIZE 240
#define ETIMEDOUT 260
#ifdef __cplusplus
}
#endif
#endif
