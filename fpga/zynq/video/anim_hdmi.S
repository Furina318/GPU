; HDMI variant of sw/kernels/anim.S. Packed rectangular canvas.
; params: W*H, warps*8, fb_base, frame, W, H, radius, bg0, bg1, box_color
; Requires stride <= W. Example: 76800 32 0x10000000 0 320 240 40 0xff142044 0xff2878ba 0xffffce40
        lui   r9,  CONST_BASE_HI
        ; 每个 SM 由第一个 warp 合并读两行常量。bar.sm 只等本 SM
        ; 的参与者，第二个 SM 即使只分到一个 warp 也能独立完成。
        tmov  r16, tid
        wmov  r17, wid
        addi  r2, r0, WARPS_PER_SM
        setp.eq p1, r17, r0
        @p1   mov r2, r0
        setp.eq p1, r17, r2
        slli  r1, r16, 2
        add   r3, r9, r1
        @p1   ld.g r4, 0(r3)
        @p1   st.s 0(r1), r4
        @p1   ld.g r4, 32(r3)
        @p1   st.s 32(r1), r4
        bar.sm
        ld.s  r10, 0(r0)          ; N
        ld.s  r11, 4(r0)          ; stride_elems
        ld.s  r12, 8(r0)          ; fb_base
        ld.s  r13, 12(r0)         ; frame
        ld.s  r22, 16(r0)         ; width
        ld.s  r25, 20(r0)         ; height
        ld.s  r31, 24(r0)         ; box_size
        ld.s  r5, 28(r0)          ; bg0
        ld.s  r6, 32(r0)          ; bg1
        ld.s  r4, 36(r0)          ; box_color
        slli  r17, r17, 3
        add   r16, r16, r17       ; idx = tid + wid*8
        slli  r18, r16, 2
        add   r18, r18, r12       ; 每 lane 地址 = fb + idx*4
        slli  r19, r11, 2         ; 字节步长 = stride_elems*4
        ; r17 是当前 warp 第一个像素的编号。用它统一判断是否还需下一轮。
        slli  r7, r13, 2          ; 条纹相位 frame*4
        slli  r8, r13, 1          ; by = frame*2
        add   r9, r8, r13         ; bx = frame*3，下方按宽高分别取模

        ; Reduce coordinates only once per launch. Each lane starts in row 0.
        remu  r9, r9, r22
        remu  r8, r8, r25
        mov   r23, r16
        mov   r24, r0
draw:
        setp.ltu p1, r16, r10
        add   r26, r7, r23
        add   r26, r26, r24
        andi  r26, r26, 32
        setp.ne p2, r26, r0
        mov   r28, r5
        @p2   mov r28, r6
        sub   r30, r23, r9
        setp.ltu p2, r23, r9
        @p2   add r30, r30, r22
        sub   r29, r24, r8
        setp.ltu p2, r24, r8
        @p2   add r29, r29, r25
        add   r30, r30, r29
        setp.ltu p2, r30, r31
        @p2   mov r28, r4
        @p1   st.g 0(r18), r28
        add   r18, r18, r19
        add   r16, r16, r11
        add   r23, r23, r11
        setp.ltu p2, r23, r22
        @!p2  sub r23, r23, r22
        @!p2  addi r24, r24, 1
        add   r17, r17, r11
        setp.ltu p3, r17, r10
        ipdom done
        @p3   br.simt draw, done
done:
        exit
