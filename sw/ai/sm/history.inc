; v1 decode only. Each SM has one warp for each of four 32-wide heads.
; Arg 11 is an aligned cut in positions. Arg 15 addresses four 512 B rows.
; SM0 reads [0,cut). SM1 appends K,V and reads [cut,length+1).
score_half:
    lui r31, CONST_BASE_HI
    wmov r13, wid
    andi r14, r13, 3
    setp.ne p2, r13, r14
    tmov r10, tid
    setp.eq p3, r10, r0
    slli r10, r10, 2
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r5, 16(r31)
    ld.g r7, 24(r31)
    ld.g r8, 28(r31)
    ld.g r9, 32(r31)
    ld.g r15, 36(r31)
    ld.g r6, 44(r31)
    ld.g r11, 60(r31)
    imad r1, r14, r8, r1
    add r1, r1, r10
    imad r2, r14, r15, r2
    add r2, r2, r10
    imad r3, r14, r15, r3
    add r3, r3, r10
    slli r14, r14, 9
    add r11, r11, r14
    ld.g r25, 0(r1)
    ld.g r26, 32(r1)
    ld.g r27, 64(r1)
    ld.g r28, 96(r1)
    mov r12, r6
    @!p2 br.simt half_position, half_end
    imad r13, r5, r8, r2
    imad r14, r5, r8, r3
    add r1, r1, r7
    mov r15, r0
half_append:
    add r16, r1, r15
    ld.g r17, 0(r16)
    add r16, r16, r7
    ld.g r18, 0(r16)
    add r16, r13, r15
    st.g 0(r16), r17
    add r16, r14, r15
    st.g 0(r16), r18
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt half_append, half_upper
half_upper:
    imad r2, r6, r8, r2
    slli r15, r6, 2
    add r11, r11, r15
    addi r12, r5, 1
    sub r12, r12, r6
half_position:
    ld.g r16, 0(r2)
    fmul r16, r16, r25
    reduce.add.f32 r20, r16, r0
    ld.g r16, 32(r2)
    fmul r16, r16, r26
    reduce.add.f32 r20, r16, r20
    ld.g r16, 64(r2)
    fmul r16, r16, r27
    reduce.add.f32 r20, r16, r20
    ld.g r16, 96(r2)
    fmul r16, r16, r28
    reduce.add.f32 r20, r16, r20
    @p3 fmul r20, r20, r9
    @p3 st.g 0(r11), r20
    addi r11, r11, 4
    add r2, r2, r8
    addi r12, r12, -1
    setp.ne p1, r12, r0
    @p1 br.simt half_position, half_end
half_end:
    exit

; Reuse the ordinary per-head softmax, probability and ordered V loops.
; r13 is the logical head, r6 the exclusive prefix length.
gather_head:
    ld.g r15, 60(r31)
    slli r13, r13, 9
    add r15, r15, r13
    add r15, r15, r10
    mov r5, r6
    slli r12, r5, 2
    add r12, r12, r11
    mov r14, r11
    lui r22, -2048
    mov r19, r22
gather_group:
    add r16, r14, r10
    setp.ltu p2, r16, r12
    @p2 ld.g r17, 0(r15)
    @p2 st.s 0(r16), r17
    @p2 fmax r19, r19, r17
    addi r15, r15, 32
    addi r14, r14, 32
    setp.ltu p1, r14, r12
    @p1 br.simt gather_group, gather_max
gather_max:
    reduce.max.f32 r19, r19, r22
    j softmax
