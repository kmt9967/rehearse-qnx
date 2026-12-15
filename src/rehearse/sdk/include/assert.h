/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifdef __cplusplus
extern "C" {
#endif
#undef assert
void __assert(const char *, const char *, unsigned, const char *) __attribute__((noreturn));
#ifdef NDEBUG
#define assert(x) ((void)0)
#else
#define assert(x) ((x) ? (void)0 : __assert(#x, __FILE__, __LINE__, __func__))
#endif
#ifdef __cplusplus
}
#endif
