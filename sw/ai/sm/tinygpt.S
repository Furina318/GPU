; Single resident SGK1 image. SM-local barriers only.
; The entry table must match Op in sm_forward.hpp. All offsets are bytes.
j embed
j norm
j quant
j post
j gelu
j attention
j append_kv
j norm_quant
j score_half
j gather_scores
j norm_tree
j post_gelu
j quant_columns
j ffn_rows
j residual_norm
j embed_norm
j post_kv
j post_stream
j post_rows_stream
j ffn_rows_cached

; ids, embedding INT8, embedding scales, position, X, rows, width, warps
embed:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 24(r31)
    ld.g r25, 28(r31)
    wmov r24, wid
    slli r26, r7, 2
    slli r27, r24, 2
    add r1, r1, r27
    sub r6, r6, r24
    imad r4, r24, r26, r4
    imad r5, r24, r26, r5
    addi r27, r25, -1
    mul r26, r26, r27
    slli r27, r25, 2
    tmov r8, tid
    slli r9, r8, 2
    add r4, r4, r9
    add r5, r5, r9
    andi r10, r8, -4
    andi r11, r8, 3
    slli r11, r11, 3
embed_row:
    ld.g r12, 0(r1)
    imad r13, r12, r7, r2
    add r13, r13, r10
    slli r12, r12, 2
    add r12, r12, r3
    ld.g r14, 0(r12)
    mov r15, r7
embed_group:
    ld.g r16, 0(r13)
    ld.g r17, 0(r4)
    srl r16, r16, r11
    slli r16, r16, 24
    srai r16, r16, 24
    i2f r16, r16
    fmul r16, r16, r14
    fadd r16, r16, r17
    st.g 0(r5), r16
    addi r13, r13, 8
    addi r4, r4, 32
    addi r5, r5, 32
    addi r15, r15, -8
    setp.ne p1, r15, r0
    @p1 br.simt embed_group, embed_next
embed_next:
    add r1, r1, r27
    add r4, r4, r26
    add r5, r5, r26
    setp.ltu p1, r25, r6
    sub r6, r6, r25
    @p1 br.simt embed_row, embed_end
embed_end:
    exit

; X, normalized, gamma, beta, rows, width, warps.
; One warp per row. Each local slot owns 4 KiB, including sum8 scratch.
norm_quant:
    addi r30, r0, 1
    wmov r24, wid
    j norm_begin
norm:
    mov r30, r0
    wmov r24, wid
norm_begin:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 76(r31)
    ld.g r8, 64(r31)
    ld.g r25, 24(r31)
    andi r21, r24, 3
    slli r21, r21, 12
    sub r5, r5, r24
    tmov r9, tid
    setp.eq p3, r9, r0
    slli r9, r9, 2
    add r1, r1, r9
    add r2, r2, r9
    i2f r10, r6
    setp.ne p2, r30, r0
    mov r23, r6
    slli r6, r6, 2
    imad r1, r24, r6, r1
    @!p2 mov r23, r6
    imad r2, r24, r23, r2
    addi r26, r25, -1
    mul r26, r26, r6
    ; r9/r12 include the warp-private offset. Gamma and beta are shared
    ; across rows, so subtract that offset from their bases once.
    add r9, r9, r21
    sub r3, r3, r21
    sub r4, r4, r21
    add r11, r6, r9
norm_row:
    mov r20, r0
    mov r12, r9
mean_loop:
    ld.g r13, 0(r1)
    st.s 32(r12), r13
#ifdef TINYAI_SHARED_REDUCE
    st.s 0(r9), r13
#include "sum8.inc"
#else
    reduce.add.f32 r20, r13, r20
#endif
    addi r1, r1, 32
    addi r12, r12, 32
    setp.ne p1, r12, r11
    @p1 br.simt mean_loop, variance
variance:
    @p3 fdiv r14, r20, r10
#ifdef TINYAI_SHARED_REDUCE
    @p3 st.s 0(r21), r14
    ld.s r14, 0(r21)
#else
    shfl.idx r14, r14, r0
#endif
    mov r20, r0
    mov r12, r9
var_loop:
    ld.s r13, 32(r12)
    fsub r13, r13, r14
    st.s 32(r12), r13
    fmul r15, r13, r13
#ifdef TINYAI_SHARED_REDUCE
    st.s 0(r9), r15
#include "sum8.inc"
#else
    reduce.add.f32 r20, r15, r20
#endif
    addi r12, r12, 32
    setp.ne p1, r12, r11
    @p1 br.simt var_loop, affine
affine:
    @p3 fdiv r14, r20, r10
    @p3 fadd r14, r14, r7
    @p3 fsqrt r14, r14
    @p3 fdiv r14, r8, r14
#ifdef TINYAI_SHARED_REDUCE
    @p3 st.s 0(r21), r14
    ld.s r14, 0(r21)
#else
    shfl.idx r14, r14, r0
#endif
    mov r12, r9
    setp.ne p1, r30, r0
    @p1 br.simt affine_pack, norm_end
affine_loop:
#include "affine.inc"
    st.g 0(r2), r13
    addi r2, r2, 32
    addi r12, r12, 32
    setp.ne p1, r12, r11
    @p1 br.simt affine_loop, norm_next
norm_next:
    add r1, r1, r26
    add r2, r2, r26
    setp.ltu p1, r25, r5
    sub r5, r5, r25
    @p1 br.simt norm_row, norm_end
norm_end:
    exit

; One 128-channel row per warp. Keep the affine output in private scratch,
; accumulate abs maxima and reuse the exact quantization/packing path.
; Argument 1 is packed A and argument 7 is the scale destination.
affine_pack:
    mov r22, r0
affine_pack_loop:
#include "affine.inc"
    st.s 32(r12), r13
    slli r13, r13, 1
    srli r13, r13, 1
    fmax r22, r22, r13
    addi r12, r12, 32
    setp.ne p1, r12, r11
    @p1 br.simt affine_pack_loop, affine_peak
affine_peak:
    mov r15, r22
    ld.g r3, 28(r31)
    slli r4, r24, 2
    add r3, r3, r4
    sub r10, r9, r21
    slli r10, r10, 2
    add r10, r10, r21
    add r13, r10, r6
    ld.g r6, 80(r31)
    ld.g r7, 72(r31)
    j peak_reduce

; input, packed A, row scales, rows, K, warps. K multiple of 32.
; One writer per packed word. Adding 1.5*2^23 rounds to nearest even.
quant:
    mov r30, r0
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 80(r31)
    ld.g r7, 72(r31)
    ld.g r8, 64(r31)
    ld.g r25, 20(r31)
    wmov r24, wid
    andi r21, r24, 3
    slli r21, r21, 12
    sub r4, r4, r24
    slli r11, r5, 2
    imad r1, r24, r11, r1
    imad r2, r24, r5, r2
    slli r26, r24, 2
    add r3, r3, r26
    addi r26, r25, -1
    mul r26, r26, r5
    slli r27, r26, 2
    slli r28, r25, 2
    tmov r9, tid
    slli r9, r9, 2
    add r1, r1, r9
    add r2, r2, r9
    slli r10, r9, 2
    setp.eq p3, r9, r0
    add r9, r9, r21
    add r10, r10, r21
    add r12, r9, r11
    add r13, r10, r11
quant_row:
    mov r14, r9
    mov r15, r0
peak_loop:
    ld.g r16, 0(r1)
    st.s 32(r14), r16
    slli r16, r16, 1
    srli r16, r16, 1
    fmax r15, r15, r16
    addi r1, r1, 32
    addi r14, r14, 32
    setp.ne p1, r14, r12
    @p1 br.simt peak_loop, peak_reduce
peak_reduce:
#ifdef TINYAI_SHARED_REDUCE
    ; Lane zero already holds the first partial maximum.
    st.s 0(r9), r15
    ld.s r16, 4(r21)
    @p3 fmax r15, r15, r16
    ld.s r16, 8(r21)
    @p3 fmax r15, r15, r16
    ld.s r16, 12(r21)
    @p3 fmax r15, r15, r16
    ld.s r16, 16(r21)
    @p3 fmax r15, r15, r16
    ld.s r16, 20(r21)
    @p3 fmax r15, r15, r16
    ld.s r16, 24(r21)
    @p3 fmax r15, r15, r16
    ld.s r16, 28(r21)
    @p3 fmax r15, r15, r16
#else
    reduce.max.f32 r15, r15, r0
#endif
    @p3 fdiv r15, r15, r6
    setp.feq p1, r15, r0
    @p1 mov r15, r8
    @p3 st.g 0(r3), r15
#ifdef TINYAI_SHARED_REDUCE
    @p3 st.s 0(r21), r15
    ld.s r15, 0(r21)
#else
    shfl.idx r15, r15, r0
#endif
    mov r14, r10
pack_loop:
    ld.s r16, 32(r14)
    ld.s r17, 36(r14)
    ld.s r18, 40(r14)
    ld.s r19, 44(r14)
#include "pack.inc"
    st.g 0(r2), r16
    addi r2, r2, 32
    addi r14, r14, 128
    setp.ne p1, r14, r13
    @p1 br.simt pack_loop, quant_next
quant_next:
    ; Fused producers share the packer. Each row reuses a private slot.
    setp.ne p1, r30, r0
    @p1 br.simt norm_pack_next, quant_end
    add r1, r1, r27
    add r2, r2, r26
    add r3, r3, r28
    setp.ltu p1, r25, r4
    sub r4, r4, r25
    @p1 br.simt quant_row, quant_end
    exit
norm_pack_next:
    add r24, r24, r25
    setp.ltu p1, r25, r5
    @!p1 br.simt quant_end, quant_end
    addi r11, r0, 1
    setp.eq p1, r30, r11
    @p1 br.simt norm_begin, quant_end
    addi r11, r0, 3
    setp.eq p1, r30, r11
    @p1 br.simt ffn_cached_restart, quant_end
    j ffn_restart
quant_end:
    exit

; INT32 C, activation scales, weight scales, bias or 0, residual or 0,
; output, rows, N, warps, optional KV base. N is a multiple of 8 * warps.
; For a single-row stream the last three words are tail N, semaphore, ticket.
post_stream:
post_kv:
    lui r31, CONST_BASE_HI
    ld.g r30, 36(r31)
    j post_begin
post:
    lui r31, CONST_BASE_HI
    mov r30, r0
post_begin:
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 24(r31)
    ld.g r8, 28(r31)
    setp.ne p2, r4, r0
    setp.ne p3, r5, r0
    ld.g r18, 32(r31)
    slli r18, r18, 5
    wmov r19, wid
    slli r19, r19, 5
    tmov r9, tid
    slli r9, r9, 2
    add r9, r9, r19
    add r1, r1, r9
    add r5, r5, r9
    add r6, r6, r9
    slli r8, r8, 2
    add r20, r8, r9
    addi r12, r0, 1
    setp.ne p1, r7, r12
    @p1 br.simt post_prefill, post_end
    ; Decode uses one activation scale, with no shared scratch or row loop.
    ld.g r10, 0(r2)
post_group:
    add r12, r3, r9
    add r13, r4, r9
    ld.g r14, 0(r1)
    ld.g r15, 0(r12)
    @p2 ld.g r16, 0(r13)
    @p3 ld.g r17, 0(r5)
    i2f r14, r14
    fmul r14, r14, r10
    fmul r14, r14, r15
    @p2 fadd r14, r14, r16
    @p3 fadd r14, r14, r17
    st.g 0(r6), r14
    add r1, r1, r18
    add r5, r5, r18
    add r6, r6, r18
    add r9, r9, r18
    setp.ne p1, r9, r20
    @p1 br.simt post_group, post_end
    setp.eq p1, r30, r0
    @p1 br.simt post_end, post_end
    ld.g r11, 40(r31)
    ld.g r12, 44(r31)
    slli r30, r30, 2
    add r20, r20, r30
    mov r30, r0
post_wait:
    ld.g r13, 0(r11)
    setp.ne p1, r13, r12
    @p1 br.simt post_wait, post_group
    j post_group
post_prefill:
    ; Stage up to 128 activation scales in each warp's private 512 B.
    ; r19 = wid * 32. Load only the live lanes of the final group.
    andi r21, r19, 96
    slli r21, r21, 4
    sub r22, r9, r19
    slli r7, r7, 2
    mov r23, r0
post_scales:
    add r24, r2, r22
    add r25, r21, r22
    setp.ltu p1, r22, r7
    @p1 ld.g r10, 0(r24)
    @p1 st.s 0(r25), r10
    addi r22, r22, 32
    addi r23, r23, 32
    setp.ltu p1, r23, r7
    @p1 br.simt post_scales, post_columns
post_columns:
    ; Hold eight weight scales and biases across every row in the tile.
    add r12, r3, r9
    add r13, r4, r9
    ld.g r15, 0(r12)
    @p2 ld.g r16, 0(r13)
    mov r22, r1
    mov r23, r5
    mov r24, r6
    mov r25, r21
    add r26, r21, r7
    mov r27, r8
    setp.eq p1, r30, r0
    @p1 br.simt post_rows, post_next
    ; Split v1 prefill consumes only Q in work. Write K and V directly
    ; into eight contiguous [128 positions x 32 channels] cache planes.
    ; r9 is the byte offset within the interleaved QKV row.
    addi r28, r0, 128
    slli r29, r28, 2
    setp.ltu p1, r9, r29
    @p1 br.simt post_rows, post_next
    mov r27, r28
    sub r29, r9, r29
    srli r29, r29, 7
    slli r29, r29, 14
    andi r24, r9, 127
    add r24, r24, r29
    add r24, r24, r30
post_rows:
    ld.g r14, 0(r22)
    @p3 ld.g r17, 0(r23)
    ld.s r10, 0(r25)
    i2f r14, r14
    fmul r14, r14, r10
    fmul r14, r14, r15
    @p2 fadd r14, r14, r16
    @p3 fadd r14, r14, r17
    st.g 0(r24), r14
    add r22, r22, r8
    add r23, r23, r8
    add r24, r24, r27
    addi r25, r25, 4
    setp.ne p1, r25, r26
    @p1 br.simt post_rows, post_next
post_next:
    add r1, r1, r18
    add r5, r5, r18
    add r6, r6, r18
    add r9, r9, r18
    setp.ne p1, r9, r20
    @p1 br.simt post_columns, post_end
post_end:
    exit

; In-place GELU, count, warps. Count is a multiple of 8 * warps.
gelu:
#define GELU_LOOP gelu_loop
#define GELU_END gelu_end
#include "gelu.inc"
#undef GELU_LOOP
#undef GELU_END

; Packed down input, up C, up scales, down scales, channel scales, bias, rows.
ffn_rows:
    wmov r24, wid
ffn_restart:
#define POST_GELU
#define FFN_ROWS
#define GELU_LOOP ffn_loop
#define GELU_END ffn_end
#include "gelu.inc"
#undef GELU_LOOP
#undef GELU_END

; Four live warps per SM load disjoint 32 B stripes into [12288,14336)
; and [14336,16384) once per tile. Keep the same seven-word launch ABI.
ffn_rows_cached:
    wmov r24, wid
    lui r31, CONST_BASE_HI
    ld.g r1, 16(r31)
    ld.g r2, 20(r31)
    andi r3, r24, 3
    slli r3, r3, 5
    tmov r4, tid
    slli r4, r4, 2
    add r3, r3, r4
    add r1, r1, r3
    add r2, r2, r3
    lui r4, 3
    add r4, r4, r3
    addi r5, r0, 8
    slli r6, r5, 8
    add r6, r4, r6
    addi r11, r0, -256
ffn_cache:
    ld.g r7, 0(r1)
    ld.g r8, 0(r2)
    ld.g r9, 128(r1)
    ld.g r10, 128(r2)
    st.s 0(r4), r7
    st.s 0(r6), r8
    st.s 128(r4), r9
    st.s 128(r6), r10
    sub r1, r1, r11
    sub r2, r2, r11
    sub r4, r4, r11
    sub r6, r6, r11
    addi r5, r5, -1
    setp.ne p1, r5, r0
    @p1 br.simt ffn_cache, ffn_cached
ffn_cached:
    bar.sm
ffn_cached_restart:
#define FFN_CACHE
#define GELU_LOOP ffn_cached_loop
#define GELU_END ffn_cached_end
#include "gelu.inc"
#undef GELU_LOOP
#undef GELU_END
#undef FFN_CACHE
#undef FFN_ROWS
#undef POST_GELU

; output, INT32 C, row scale, peaks, channel scales, bias, first groups,
; optional completion semaphore address and ticket
post_gelu:
#define POST_GELU
#define GELU_LOOP post_gelu_loop
#define GELU_END post_gelu_end
#include "gelu.inc"
#undef GELU_LOOP
#undef GELU_END
#undef POST_GELU

#include "quant_columns.inc"

; Q, K cache, V cache, Y, first position, rows, model and head width in
; bytes, scale, head stride in KV, live slots/SM, SM1 head offset,
; split rows across SMs, reuse probabilities, physical slots/SM.
; For split prefill CP retires append_kv before either SM reads the cache.
gather_scores:
    addi r30, r0, 2
    j attn_begin
append_kv:
    addi r30, r0, 1
    j attn_begin
attention:
    mov r30, r0
attn_begin:
    lui r31, CONST_BASE_HI
    wmov r13, wid
    ld.g r14, 56(r31)
    setp.ltu p1, r13, r14
    @!p1 sub r13, r13, r14
    ld.g r15, 40(r31)
    setp.ltu p2, r13, r15
    @!p2 br.simt attn_end, attn_end
    ; Local warp slot owns 1 KiB: reduction, Q and scores at +0, +32, +192.
    slli r21, r13, 10
    ld.g r14, 44(r31)
    @!p1 add r13, r13, r14
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 24(r31)
    ld.g r8, 28(r31)
    ld.g r9, 32(r31)
    ld.g r14, 36(r31)
    imad r1, r13, r8, r1
    imad r4, r13, r8, r4
    imad r2, r13, r14, r2
    imad r3, r13, r14, r3
    ; r6 is the exclusive position limit. In split mode SM1 starts at row 1.
    add r6, r5, r6
    ld.g r24, 48(r31)
    @!p1 add r5, r5, r24
    mul r14, r24, r7
    @!p1 add r4, r4, r14
    @!p1 add r1, r1, r14
    @!p1 add r1, r1, r14
    @!p1 add r1, r1, r14
    tmov r10, tid
    slli r10, r10, 2
    setp.eq p3, r10, r0
#ifdef TINYAI_SHARED_REDUCE
    add r23, r21, r10
#else
    ; No shared reduction scratch needed.
#endif
    addi r11, r21, 192
    setp.eq p1, r30, r0
    @p1 br.simt attn_row, attn_end
    addi r14, r0, 2
    setp.eq p1, r30, r14
    @p1 br.simt gather_head, attn_end

; One writer per (head, row). QKV rows are interleaved, K/V rows contiguous.
kv_row:
    imad r13, r5, r8, r2
    imad r14, r5, r8, r3
    mov r15, r10
kv_group:
    add r16, r1, r15
    add r16, r16, r7
    ld.g r17, 0(r16)
    add r16, r16, r7
    ld.g r18, 0(r16)
    add r16, r13, r15
    st.g 0(r16), r17
    add r16, r14, r15
    st.g 0(r16), r18
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt kv_group, kv_next
kv_next:
    addi r5, r5, 2
    addi r16, r0, 6
    imad r1, r16, r7, r1
    setp.ltu p1, r5, r6
    @p1 br.simt kv_row, attn_end
    exit

attn_row:
    ld.g r24, 48(r31)
    setp.eq p2, r24, r0
    mul r12, r5, r8
    add r13, r2, r12
    add r14, r3, r12
#ifndef TINYAI_SHARED_REDUCE
    ; A 32-wide head fits in four lane registers. Split prefill already
    ; published KV and can bypass the whole copy loop.
    addi r16, r0, 128
    setp.ne p1, r8, r16
    @p1 br.simt save_generic, scores
    add r16, r1, r10
    ld.g r25, 0(r16)
    ld.g r26, 32(r16)
    ld.g r27, 64(r16)
    ld.g r28, 96(r16)
    @!p2 br.simt scores, scores
    add r16, r16, r7
    add r13, r13, r10
    add r14, r14, r10
    ld.g r17, 0(r16)
    ld.g r18, 32(r16)
    ld.g r19, 64(r16)
    ld.g r20, 96(r16)
    st.g 0(r13), r17
    st.g 32(r13), r18
    st.g 64(r13), r19
    st.g 96(r13), r20
    add r16, r16, r7
    ld.g r17, 0(r16)
    ld.g r18, 32(r16)
    ld.g r19, 64(r16)
    ld.g r20, 96(r16)
    st.g 0(r14), r17
    st.g 32(r14), r18
    st.g 64(r14), r19
    st.g 96(r14), r20
    j scores
save_generic:
#endif
    mov r15, r10
save_kv:
    add r16, r1, r15
    ld.g r17, 0(r16)
    add r18, r21, r15
    st.s 32(r18), r17
    ; With one warp per head, append K and V here and read only that prefix.
    @p2 add r16, r16, r7
    @p2 ld.g r17, 0(r16)
    @p2 add r16, r16, r7
    @p2 ld.g r18, 0(r16)
    @p2 add r16, r13, r15
    @p2 st.g 0(r16), r17
    @p2 add r16, r14, r15
    @p2 st.g 0(r16), r18
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt save_kv, scores
scores:
    addi r5, r5, 1
    slli r12, r5, 2
    add r12, r12, r11
    mov r13, r2
    mov r14, r11
    lui r19, -2048
#ifndef TINYAI_SHARED_REDUCE
    addi r16, r0, 128
    setp.ne p1, r8, r16
    @p1 br.simt score_position, softmax
    add r13, r13, r10
score32:
    ; Group the four coalesced reads for ordinary per-head scoring.
    ld.g r15, 0(r13)
    ld.g r16, 32(r13)
    ld.g r17, 64(r13)
    ld.g r18, 96(r13)
    fmul r15, r15, r25
    fmul r16, r16, r26
    fmul r17, r17, r27
    fmul r18, r18, r28
    reduce.add.f32 r20, r15, r0
    reduce.add.f32 r20, r16, r20
    reduce.add.f32 r20, r17, r20
    reduce.add.f32 r20, r18, r20
    @p3 fmul r20, r20, r9
    @p3 fmax r19, r19, r20
    @p3 st.s 0(r14), r20
    add r13, r13, r8
    addi r14, r14, 4
    setp.ne p1, r14, r12
    @p1 br.simt score32, softmax
    j softmax
#endif
score_position:
    mov r15, r10
    mov r20, r0
score_group:
    add r16, r13, r15
    ld.g r17, 0(r16)
    add r16, r21, r15
    ld.s r18, 32(r16)
    fmul r17, r17, r18
#ifdef TINYAI_SHARED_REDUCE
    st.s 0(r23), r17
#include "sum8.inc"
#else
    reduce.add.f32 r20, r17, r20
#endif
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt score_group, score_store
score_store:
    @p3 fmul r20, r20, r9
    @p3 fmax r19, r19, r20
    @p3 st.s 0(r14), r20
    add r13, r13, r8
    addi r14, r14, 4
    setp.ne p1, r14, r12
    @p1 br.simt score_position, softmax
softmax:
#ifdef TINYAI_SHARED_REDUCE
    @p3 st.s 0(r21), r19
    ld.s r19, 0(r21)
#else
    shfl.idx r19, r19, r0
#endif
    mov r14, r11
    mov r20, r0
exp_group:
    add r16, r14, r10
    setp.ltu p2, r16, r12
    ; FMA has no predicate field. Skip padded lanes for the whole polynomial.
    @!p2 br.simt exp_done, exp_done
    ld.s r24, 0(r16)
    fsub r24, r24, r19
#include "exp.inc"
    st.s 0(r16), r24
exp_done:
#ifdef TINYAI_SHARED_REDUCE
    @!p2 mov r24, r0
    st.s 0(r23), r24
#include "sum8.inc"
#else
    @p2 reduce.add.f32 r20, r24, r20
#endif
    addi r14, r14, 32
    setp.ltu p1, r14, r12
    @p1 br.simt exp_group, normalize_probs
normalize_probs:
#ifdef TINYAI_SHARED_REDUCE
    @p3 st.s 0(r21), r20
    ld.s r20, 0(r21)
#else
    ; The last masked fold writes participating lanes only. Broadcast
    ; its lane-zero sum before normalizing the earlier full groups.
    shfl.idx r20, r20, r0
#endif
    ld.g r24, 52(r31)
    setp.eq p1, r24, r0
    @p1 br.simt weighted, attn_next
    ; Eight positions at once. Mask padding in the final group.
    mov r14, r11
prob_group:
    add r16, r14, r10
    setp.ltu p2, r16, r12
    @p2 ld.s r17, 0(r16)
    @p2 fdiv r17, r17, r20
    @p2 st.s 0(r16), r17
    addi r14, r14, 32
    setp.ltu p1, r14, r12
    @p1 br.simt prob_group, prob_done
prob_done:
    ; Each lane accumulates 2 (debug) or 4 (v1) dimensions in token order.
    addi r16, r0, 64
    setp.ltu p2, r16, r8
    mov r14, r11
    add r13, r3, r10
    mov r17, r0
    mov r18, r0
    mov r19, r0
    mov r20, r0
reuse_value:
    ; Consume each V group before loading the next. Neighboring warps
    ; can use the LSU during the multiply and the ordered accumulation.
    ld.s r16, 0(r14)
    ld.g r24, 0(r13)
    fmul r24, r16, r24
    fadd r17, r17, r24
    ld.g r25, 32(r13)
    fmul r25, r16, r25
    fadd r18, r18, r25
    @p2 ld.g r26, 64(r13)
    @p2 fmul r26, r16, r26
    @p2 fadd r19, r19, r26
    @p2 ld.g r27, 96(r13)
    @p2 fmul r27, r16, r27
    @p2 fadd r20, r20, r27
    add r13, r13, r8
    addi r14, r14, 4
    setp.ne p1, r14, r12
    @p1 br.simt reuse_value, reuse_store
reuse_store:
    add r16, r4, r10
    st.g 0(r16), r17
    st.g 32(r16), r18
    @p2 st.g 64(r16), r19
    @p2 st.g 96(r16), r20
    j attn_next
; Serial comparison path: repeat the division for each V group.
weighted:
    mov r15, r10
value_group:
    mov r14, r11
    add r13, r3, r15
    mov r17, r0
value_position:
    ld.s r16, 0(r14)
    fdiv r16, r16, r20
    ld.g r18, 0(r13)
    fmul r16, r16, r18
    fadd r17, r17, r16
    add r13, r13, r8
    addi r14, r14, 4
    setp.ne p1, r14, r12
    @p1 br.simt value_position, value_store
value_store:
    add r16, r4, r15
    st.g 0(r16), r17
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt value_group, attn_next
attn_next:
    ld.g r24, 48(r31)
    add r5, r5, r24
    imad r14, r24, r7, r7
    add r1, r1, r14
    add r1, r1, r14
    add r1, r1, r14
    add r4, r4, r14
    setp.ltu p1, r5, r6
    @p1 br.simt attn_row, attn_end
attn_end:
    exit

#include "history.inc"

#include "norm_tree.inc"
#include "decode_norm.inc"
#include "post_rows.inc"
