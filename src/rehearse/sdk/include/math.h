/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_MATH_H
#define _REHEARSE_MATH_H
#ifdef __cplusplus
extern "C" {
#endif
double sin(double); double cos(double); double tan(double); double atan2(double, double);
double sqrt(double); double pow(double, double); double exp(double); double log(double);
double fabs(double); double floor(double); double ceil(double); double fmod(double, double);
#ifdef __cplusplus
}
#endif
#endif
