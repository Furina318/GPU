; exp(r24) on [-80,0]. Clobbers r25..30. Match shader_exp in tinygpt.cpp.
ld.g r25, 104(r31)
fmax r24, r24, r25
ld.g r25, 92(r31)
ld.g r26, 72(r31)
fmul r27, r24, r25
fadd r27, r27, r26
sub r28, r27, r26
fsub r27, r27, r26
slli r28, r28, 23
ld.g r29, 64(r31)
add r28, r28, r29
ld.g r25, 96(r31)
ld.g r26, 100(r31)
fmul r25, r25, r27
fmul r26, r26, r27
fsub r24, r24, r25
fsub r24, r24, r26
ld.g r30, 108(r31)
ld.g r25, 112(r31)
fma.f32 r30, r30, r24, r25
ld.g r25, 116(r31)
fma.f32 r30, r30, r24, r25
ld.g r25, 120(r31)
fma.f32 r30, r30, r24, r25
ld.g r25, 124(r31)
fma.f32 r30, r30, r24, r25
ld.g r25, 68(r31)
fma.f32 r30, r30, r24, r25
fma.f32 r30, r30, r24, r29
fma.f32 r30, r30, r24, r29
fmul r24, r30, r28
