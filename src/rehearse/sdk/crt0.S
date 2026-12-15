/* Rehearse startup code: same entry contract as a QNX 8.0 executable.
 * argc, argv, envp and auxv are on the initial stack; libc is initialised
 * before main() and exit() gets its result. */
#if defined(__x86_64__)
    .text
    .globl _start
    .type _start, @function
_start:
    xorl %ebp, %ebp
    movl (%rsp), %edi
    leaq 8(%rsp), %rsi
    leaq 16(%rsp,%rdi,8), %rdx
    movq %rdi, %r12
    movq %rsi, %r13
    movq %rdx, %r14
    xorl %ecx, %ecx
    xorl %r8d, %r8d
    andq $-16, %rsp
    call _init_libc@PLT
    movl %r12d, %edi
    movq %r13, %rsi
    movq %r14, %rdx
    call main@PLT
    movl %eax, %edi
    call exit@PLT
    ud2
#elif defined(__aarch64__)
    .text
    .globl _start
    .type _start, %function
_start:
    mov x29, #0
    mov x30, #0
    ldr w19, [sp]
    add x20, sp, #8
    add x21, x20, x19, lsl #3
    add x21, x21, #8
    mov w0, w19
    mov x1, x20
    mov x2, x21
    mov x3, #0
    mov x4, #0
    bl _init_libc
    mov w0, w19
    mov x1, x20
    mov x2, x21
    bl main
    bl exit
    brk #1
#endif
    .section .note.GNU-stack,"",%progbits
