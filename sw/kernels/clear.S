; clear.s — 用"随时间变化"的颜色填充整个帧缓冲(逐帧动画的最小内核)
; 常量: [0]=N(像素数) [4]=base_color(ARGB8888, 第 0 帧的颜色) [8]=stride_elems
;       [12]=frame(host 每帧改这一个字) [16]=speed(每帧色相推进量, 默认 6)
; 颜色公式(与 sw/verify/cases_builtin.h 的 clear_color 逐位一致):
;   t = frame * speed              (uint32 截断)
;   r = tri(t + base_r)   g = tri(2t + base_g)   b = tri(3t + base_b)
;   tri(x): x &= 511; 取 0..255 的三角波(x<256 时 x,否则 511-x)
;   color = (base & 0xFF000000) | r<<16 | g<<8 | b
; 三个通道速率 1:2:3、初相来自 base_color ⇒ 色相平滑流动;t==0 时
; tri(base_ch)==base_ch,所以第 0 帧恰好等于 base_color,--param 4=... 行为不变。
; 三角波没有回绕突变(加色法在通道 255 处会瞬间反转,看起来像闪一下)。
; 驱动契约: stride_elems == num_warps*8(必须严格相等!各 warp 的 idx = tid + wid*8
;   恰好覆盖 0..num_warps*8-1 且无重叠无空洞,前提就是这个步长;写成 ≥8 会漏元素)
; 用 warp 首像素统一判断回跳，N=0 时所有写入均被谓词屏蔽。
; 帧缓冲基址
        lui   r10, FB_BASE_HI        ; fb_base(4KB 对齐 ⇒ 一条 lui 就够,§4.2)
        lui   r9,  CONST_BASE_HI         ; 常量区基址
        ; warp 私有的 32B 常量暂存。8 个 lane 合并读取一行，再在片上广播。
        tmov  r16, tid
        wmov  r15, wid
        slli  r2, r15, 5
        slli  r1, r16, 2
        add   r3, r9, r1
        add   r1, r2, r1
        ld.g  r3, 0(r3)
        st.s  0(r1), r3
        ld.s  r11, 0(r2)          ; N        ← 共享区广播
        ld.s  r12, 4(r2)          ; base_color
        ld.s  r13, 8(r2)          ; stride_elems
        ld.s  r19, 12(r2)         ; frame
        ld.s  r20, 16(r2)         ; speed
        mul   r26, r19, r20       ; t = frame*speed(32 位截断,与 C++ uint32 一致)
        slli  r25, r26, 1         ; 2t
        add   r28, r25, r26       ; 3t
        addi  r27, r0, 255        ; alpha = base & 0xFF000000(0xFF000000 = 255<<24)
        slli  r27, r27, 24
        and   r27, r27, r12
        srli  r21, r12, 16        ; r = tri(t + base_r)
        andi  r21, r21, 0xFF
        add   r21, r21, r26
        slli  r24, r21, 23
        srai  r24, r24, 31        ; 将 bit8 扩展到全字
        xor   r21, r21, r24       ; 等价于条件取反低 8 位,无 selp 时的分支less写法
        andi  r21, r21, 0xFF
        slli  r21, r21, 16
        srli  r22, r12, 8         ; g = tri(t + base_g)
        andi  r22, r22, 0xFF
        add   r22, r22, r25       ; g 的相位用 2t
        slli  r24, r22, 23
        srai  r24, r24, 31        ; 将 bit8 扩展到全字
        xor   r22, r22, r24
        andi  r22, r22, 0xFF
        slli  r22, r22, 8
        andi  r23, r12, 0xFF      ; b = tri(3t + base_b)
        add   r23, r23, r28
        slli  r24, r23, 23
        srai  r24, r24, 31        ; 将 bit8 扩展到全字
        xor   r23, r23, r24
        andi  r23, r23, 0xFF
        or    r12, r21, r22       ; color = alpha | r | g | b
        or    r12, r12, r23
        or    r12, r12, r27
        slli  r17, r15, 3         ; 本 warp 首像素编号
        add   r16, r16, r17       ; idx = tid + wid*8(各 warp 恰好覆盖 0..num_warps*8-1,无重叠无空洞)
        slli  r14, r16, 2
        add   r14, r14, r10       ; 每 lane 地址 = fb + idx*4
        slli  r15, r13, 2         ; 字节步长 = stride_elems*4(不用 imad:乘数是常量 4,装进寄存器反而多一条)
loop:
        setp.ltu p1, r16, r11     ; p1 = idx < N。idx 单调增 ⇒ p1 只会由真变假,每轮重算即可(不需要 andp)
        @p1   st.g 0(r14), r12    ; 尾部谓词屏蔽;8 lane 地址连续 → 1 次 32B burst
        add   r14, r14, r15
        add   r16, r16, r13
        add   r17, r17, r13
        setp.ltu p2, r17, r11
        ipdom done
        @p2   br.simt loop, done  ; 条件分支必须显式给收敛点(汇编器在此前生成 ipdom)
done:
        exit
