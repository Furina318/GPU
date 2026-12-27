; anim.s — 动画内核: 斜条纹背景 + 沿对角线弹跳的菱形块
; 画面完全在 shader 里算出来, host 每帧只改几个参数(帧号与调色板)⇒ "PARAMS + LAUNCH" 就是一帧。
;
; 常量区参数:
;   [0]=N(像素数 = W*H)  [4]=stride_elems(= num_warps*8)  [8]=fb_base
;   [12]=frame(帧号)     [16]=W_mask(= W-1)               [20]=H_shift(= log2 W)
;   [24]=box_size(菱形半径, 环绕后的 dx+dy < box_size 为块内)
;   [28]=bg0  [32]=bg1(条纹两色)  [36]=box_color
; 画布要求: 方形、边长 W 是 2 的幂 ⇒ 用 and/srl 从像素号取出 x/y(非 2 的幂要 divu, 每像素多好几拍)。
; 驱动契约: stride_elems 必须严格等于 num_warps*8(理由同 clear.s); 同一份镜像可反复 LAUNCH。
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
        ld.s  r22, 16(r0)         ; W_mask
        ld.s  r25, 20(r0)         ; H_shift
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
        add   r9, r8, r13         ; bx = frame*3，减法后再对坐标取模
        ; S = max(W,stride)。当 S 为 2 的幂且分组完整时，按列着色，
        ; 每一步跨 S 个像素。当 W >= stride，S 就是 W。
        addi  r14, r22, 1         ; W
        setp.ltu p1, r14, r11
        @p1   mov r14, r11          ; 纵向步长 S = max(W,stride)
        slli  r12, r14, 3         ; 一组 8 个像素跨 8*S
        addi  r1, r12, -1
        and   r2, r12, r1         ; 分组跨度必须为 2 的幂
        and   r1, r10, r1
        or    r2, r2, r1
        addi  r1, r10, -1
        srli  r1, r1, 26          ; 只接受 1..2^26 个像素，防止 dy 向相位进位
        or    r2, r2, r1
        setp.ne p1, r2, r0
        ipdom done
        @p1   br.simt general, done
        srl   r20, r14, r25       ; 每步增加的行数
        mov   r13, r19            ; 下一列组的字节偏移
        slli  r19, r14, 2         ; 每步增加的字节数
        slli  r1, r20, 26
        add   r20, r20, r1        ; 同时推进条纹相位与 y
        mov   r15, r17            ; 本 warp 在当前列组内的起始像素
        ; 4/8 warp 已受写带宽限制，保持同一指令流以共享取指。
        addi  r1, r0, 16
        setp.ltu p1, r1, r11
column:
        and   r23, r16, r22       ; x
        srl   r24, r16, r25       ; y
        add   r1, r23, r24
        add   r1, r1, r7          ; 条纹相位
        ; r1 的高 6 位存条纹相位，符号位恰是原相位 bit 5。
        ; 低 26 位从非负 dy 开始，迭代中用 W-1 取模，不会向高位进位。
        slli  r1, r1, 26
        mov   r21, r18            ; 当前列的首地址
        mov   r17, r15
        ipdom next_column
        @p1   br.simt box_rows, next_column
        ; 整个 warp 的 x 固定。如果起始 dx >= box_size，且 8 个 lane
        ; 都不绕回 x 原点，整列只画背景。判定只用 warp 首像素，分支一致。
        sub   r2, r15, r9
        and   r2, r2, r22
        setp.ltu p2, r2, r31
        addi  r2, r2, 7
        @p2   mov r2, r14          ; S > W_mask，强制走带块的分支
        setp.ltu p2, r22, r2
        ipdom next_column
        @p2   br.simt box_rows, next_column
stripes:
        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        add   r17, r17, r12
        setp.ltu p3, r17, r10
        ipdom next_column
        @p3   br.simt stripes, next_column
        j     next_column

box_rows:
        sub   r2, r24, r8         ; y - by
        and   r2, r2, r22
        or    r1, r1, r2
        sub   r3, r23, r9
        and   r3, r3, r22         ; dx
        setp.ltu p2, r31, r3
        sub   r3, r31, r3
        @p2   mov r3, r0            ; dy < max(box_size - dx, 0)
rows:
        ; 展开 8 步。每条 st.g 覆盖连续的 8 个像素，组内不需要边界检查。
        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        setp.lt p2, r1, r0
        mov   r28, r5
        @p2   mov r28, r6
        and   r26, r1, r22
        setp.ltu p2, r26, r3
        @p2   mov r28, r4
        st.g  0(r21), r28
        add   r21, r21, r19
        add   r1, r1, r20

        add   r17, r17, r12
        setp.ltu p3, r17, r10
        ipdom next_column
        @p3   br.simt rows, next_column
next_column:
        ; W 大于 stride 时，横向偏移 stride 开始下一列。
        add   r15, r15, r11
        add   r16, r16, r11
        add   r18, r18, r13
        setp.ltu p3, r15, r14
        ipdom done
        @p3   br.simt column, done
        j     done

general:
        ; stride 不规则或末组不满时，按原始像素顺序逐 lane 检查边界。
        setp.ltu p1, r16, r10     ; p1 = idx < N(尾部屏蔽)
        ; ── 像素坐标 ──
        and   r23, r16, r22       ; x = idx & (W-1)
        srl   r24, r16, r25       ; y = idx >> log2(W)
        ; ── 背景: 斜条纹, 相位随帧号平移 ──
        add   r26, r7, r23
        add   r26, r26, r24       ; x + y + frame*4
        andi  r26, r26, 32        ; bit5 选择条纹颜色
        setp.ne p2, r26, r0
        mov   r28, r5
        @p2   mov r28, r6
        ; ── 菱形块: 中心 (bx,by) 沿对角线移动, 用 mod W 实现环绕 ──
        sub   r30, r23, r9
        and   r30, r30, r22       ; dx = (x - bx) mod W
        sub   r29, r24, r8
        and   r29, r29, r22       ; dy = (y - by) mod W
        add   r30, r30, r29
        setp.ltu p2, r30, r31     ; p2 = 块内(dx + dy < box_size)
        @p2   mov r28, r4         ; 块颜色覆盖背景
        @p1   st.g 0(r18), r28    ; 写回(尾部谓词屏蔽)
        add   r18, r18, r19
        add   r16, r16, r11

        add   r17, r17, r11
        setp.ltu p3, r17, r10
        ipdom done
        @p3   br.simt general, done
done:
        exit
