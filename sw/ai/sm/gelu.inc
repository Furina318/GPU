    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 84(r31)
    ld.g r4, 88(r31)
    ld.g r5, 68(r31)
    ld.g r6, 64(r31)
    ld.g r12, 8(r31)
    slli r12, r12, 3
    slli r13, r12, 2
    wmov r14, wid
    slli r14, r14, 5
    add r1, r1, r14
    tmov r7, tid
    slli r7, r7, 2
    add r1, r1, r7
#ifdef PEAK_GELU
    mov r15, r0
#endif
GELU_LOOP:
    ld.g r8, 0(r1)
    fmul r9, r3, r8
    fmul r9, r9, r8
    fmul r9, r9, r8
    fadd r9, r9, r8
    fmul r9, r9, r4
    setp.flt p2, r9, r0
    fadd r24, r9, r9
    @!p2 fsub r24, r0, r24
#include "exp.inc"
    fsub r10, r6, r24
    fadd r11, r6, r24
    fdiv r10, r10, r11
    @p2 fsub r10, r0, r10
    fadd r10, r6, r10
    fmul r8, r5, r8
    fmul r8, r8, r10
#ifdef PEAK_GELU
    slli r16, r8, 1
    srli r16, r16, 1
    fmax r15, r15, r16
#endif
    st.g 0(r1), r8
    add r1, r1, r13
    sub r2, r2, r12
    setp.ne p1, r2, r0
    @p1 br.simt GELU_LOOP, GELU_END
GELU_END:
#ifdef PEAK_GELU
    ld.g r17, 12(r31)
    srli r18, r14, 3
    add r17, r17, r18
    reduce.max.f32 r15, r15, r0
    setp.eq p3, r7, r0
    @p3 st.g 0(r17), r15
#endif
    exit
