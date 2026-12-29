; v1 row split. Args: C, activation scales, channel scales, bias, X or Q,
; KV (zero for in-place residual), prefix rows, suffix rows, semaphore, ticket.
; Eight warps own 64 columns per pass. Keep all channel parameters live
; across both tiles. r13..r24 are (scale,bias) for six groups of Q,K,V.
post_rows_stream:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r11, 8(r31)
    ld.g r12, 12(r31)
    ld.g r3, 16(r31)
    ld.g r4, 20(r31)
    ld.g r5, 24(r31)
    ld.g r6, 28(r31)
    tmov r8, tid
    slli r8, r8, 2
    add r2, r2, r8
    wmov r7, wid
    slli r7, r7, 5
    add r8, r8, r7
    add r1, r1, r8
    add r3, r3, r8
    add r11, r11, r8
    add r12, r12, r8
    addi r7, r0, -256
    ld.g r13, 0(r11)
    ld.g r14, 0(r12)
    sub r11, r11, r7
    sub r12, r12, r7
    ld.g r15, 0(r11)
    ld.g r16, 0(r12)
    setp.ne p3, r4, r0
    @!p3 br.simt stream_scales, stream_scales
    sub r11, r11, r7
    sub r12, r12, r7
    ld.g r17, 0(r11)
    ld.g r18, 0(r12)
    sub r11, r11, r7
    sub r12, r12, r7
    ld.g r19, 0(r11)
    ld.g r20, 0(r12)
    sub r11, r11, r7
    sub r12, r12, r7
    ld.g r21, 0(r11)
    ld.g r22, 0(r12)
    sub r11, r11, r7
    sub r12, r12, r7
    ld.g r23, 0(r11)
    ld.g r24, 0(r12)
    ; r4 addresses K at head 0 or 1. The second group is two heads
    ; further on. V begins four heads after K (128 x 32 FP32 per head).
    srli r11, r8, 7
    slli r11, r11, 14
    andi r8, r8, 127
    add r4, r4, r11
    add r4, r4, r8
    lui r12, 8
stream_scales:
    tmov r8, tid
    setp.ltu p1, r8, r5
    @p1 ld.g r9, 0(r2)
    addi r2, r2, 32
    mov r8, r0
stream_row:
    shfl.idx r10, r9, r8
    ld.g r25, 0(r1)
    sub r1, r1, r7
    ld.g r26, 0(r1)
    sub r1, r1, r7
    @!p3 ld.g r27, 0(r3)
    sub r29, r3, r7
    @!p3 ld.g r28, 0(r29)
    i2f r25, r25
    i2f r26, r26
    fmul r25, r25, r10
    fmul r26, r26, r10
    fmul r25, r25, r13
    fmul r26, r26, r15
    fadd r25, r25, r14
    fadd r26, r26, r16
    @!p3 fadd r25, r25, r27
    @!p3 fadd r26, r26, r28
    st.g 0(r3), r25
    sub r3, r3, r7
    st.g 0(r3), r26
    sub r3, r3, r7
    @!p3 br.simt stream_next, stream_next
    ld.g r25, 0(r1)
    sub r1, r1, r7
    ld.g r26, 0(r1)
    sub r1, r1, r7
    ld.g r27, 0(r1)
    sub r1, r1, r7
    ld.g r28, 0(r1)
    sub r1, r1, r7
    i2f r25, r25
    i2f r26, r26
    i2f r27, r27
    i2f r28, r28
    fmul r25, r25, r10
    fmul r26, r26, r10
    fmul r27, r27, r10
    fmul r28, r28, r10
    fmul r25, r25, r17
    fmul r26, r26, r19
    fmul r27, r27, r21
    fmul r28, r28, r23
    fadd r25, r25, r18
    fadd r26, r26, r20
    fadd r27, r27, r22
    fadd r28, r28, r24
    st.g 0(r4), r25
    add r11, r4, r12
    st.g 0(r11), r26
    add r11, r11, r12
    st.g 0(r11), r27
    add r11, r11, r12
    st.g 0(r11), r28
    addi r4, r4, 128
    addi r11, r0, 1
    slli r11, r11, 10
    add r3, r3, r11
stream_next:
    addi r5, r5, -1
    setp.eq p1, r5, r0
    @p1 br.simt stream_boundary, stream_done
    addi r8, r8, 1
    andi r8, r8, 7
    setp.ne p1, r8, r0
    @p1 br.simt stream_row, stream_boundary
    j stream_scales
stream_boundary:
    setp.eq p1, r6, r0
    @p1 br.simt stream_done, stream_done
    ; Only one warp per SM polls. Both SMs independently observe the
    ; suffix write completion before releasing their own readers.
    wmov r25, wid
    andi r25, r25, 3
    setp.ne p1, r25, r0
    @p1 br.simt stream_join, stream_join
    ld.g r26, 32(r31)
    ld.g r27, 36(r31)
stream_poll:
    ld.g r28, 0(r26)
    setp.eq p1, r28, r27
    @p1 br.simt stream_join, stream_join
    addi r29, r0, 32
stream_pause:
    addi r29, r29, -1
    setp.ne p1, r29, r0
    @p1 br.simt stream_pause, stream_poll
    j stream_poll
stream_join:
    bar.sm
    mov r5, r6
    mov r6, r0
    j stream_scales
stream_done:
    exit
