// SPDX-License-Identifier: GPL-3.0-only
// Linux i386 cdecl. Save the callee-saved registers and resume as if the switch returned.
    .text
    .globl frp_coro_switch
    .hidden frp_coro_switch
    .type frp_coro_switch, @function
    .p2align 4
frp_coro_switch:
    movl    4(%esp), %eax          // from
    movl    8(%esp), %edx          // to
    movl    %ebx, 0(%eax)
    movl    %ebp, 4(%eax)
    movl    %esi, 8(%eax)
    movl    %edi, 12(%eax)
    leal    4(%esp), %ecx
    movl    %ecx, 16(%eax)
    movl    (%esp), %ecx
    movl    %ecx, 20(%eax)
    movl    0(%edx), %ebx
    movl    4(%edx), %ebp
    movl    8(%edx), %esi
    movl    12(%edx), %edi
    movl    16(%edx), %esp
    jmp     *20(%edx)
    .size frp_coro_switch, .-frp_coro_switch

    .globl frp_coro_boot
    .hidden frp_coro_boot
    .type frp_coro_boot, @function
    .p2align 4
frp_coro_boot:
    xorl    %ebp, %ebp
    subl    $12, %esp             // keep esp aligned before calling entry(arg)
    pushl   %esi
    call    *%ebx
    ud2
    .size frp_coro_boot, .-frp_coro_boot
    .section .note.GNU-stack, "", @progbits
