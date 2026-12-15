/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_UNISTD_H
#define _REHEARSE_UNISTD_H
#include <sys/types.h>
#ifdef __cplusplus
extern "C" {
#endif
pid_t getpid(void);
pid_t getppid(void);
unsigned sleep(unsigned);
int usleep(useconds_t);
unsigned delay(unsigned);
ssize_t read(int, void *, size_t);
ssize_t write(int, const void *, size_t);
int close(int);
int isatty(int);
int pause(void);
int getopt(int, char *const[], const char *);
extern char *optarg;
extern int optind;
#ifdef __cplusplus
}
#endif
#endif
