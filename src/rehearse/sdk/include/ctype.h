/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_CTYPE_H
#define _REHEARSE_CTYPE_H
#ifdef __cplusplus
extern "C" {
#endif
int isalpha(int); int isdigit(int); int isalnum(int); int isspace(int); int isupper(int);
int islower(int); int isprint(int); int ispunct(int); int isxdigit(int);
int tolower(int); int toupper(int);
#ifdef __cplusplus
}
#endif
#endif
