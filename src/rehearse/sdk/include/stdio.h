/* Rehearse guest headers: a small, clean-room subset of the QNX 8.0 C interface.
 * Written from the public QNX 8.0 C Library Reference and the MIT/Apache-2.0
 * licensed Rust `libc` crate.  Contains no QNX SDP source.  When the QNX SDP is
 * installed, use its own headers through qcc instead. */
#ifndef _REHEARSE_STDIO_H
#define _REHEARSE_STDIO_H
#include <stdarg.h>
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef struct _Filet { char __opaque[256]; } FILE;
extern FILE _Stdin, _Stdout, _Stderr;
#define stdin (&_Stdin)
#define stdout (&_Stdout)
#define stderr (&_Stderr)
#define EOF (-1)
int printf(const char *, ...) __attribute__((format(printf, 1, 2)));
int fprintf(FILE *, const char *, ...) __attribute__((format(printf, 2, 3)));
int snprintf(char *, size_t, const char *, ...) __attribute__((format(printf, 3, 4)));
int sprintf(char *, const char *, ...) __attribute__((format(printf, 2, 3)));
int vprintf(const char *, va_list);
int vfprintf(FILE *, const char *, va_list);
int vsnprintf(char *, size_t, const char *, va_list);
int sscanf(const char *, const char *, ...);
int puts(const char *);
int putchar(int);
int fputs(const char *, FILE *);
int fputc(int, FILE *);
int fflush(FILE *);
void perror(const char *);
FILE *fopen(const char *, const char *);
int fclose(FILE *);
size_t fread(void *, size_t, size_t, FILE *);
size_t fwrite(const void *, size_t, size_t, FILE *);
char *fgets(char *, int, FILE *);
int getchar(void);
int setvbuf(FILE *, char *, int, size_t);
#ifdef __cplusplus
}
#endif
#endif
