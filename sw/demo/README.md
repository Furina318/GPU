# sw/demo —— host 驱动侧的 demo

这里每个 demo 都是"**一个内核镜像 + 一个 host 驱动**"的组合:

| 文件 | 角色 |
|---|---|
| `sw/demo/demo.hpp` | **公共框架**(header-only): 所有 demo 共用的样板 |
| `sw/demo/anim.cpp` + `sw/kernels/anim.S` | demo 1: 画面**由 shader 逐像素算出来** |
| `sw/demo/car.cpp` + `sw/kernels/car_vtx.S` | demo 2(默认): **2D 引擎**画 —— shader 只算 6 个顶点, 填充/搬移/光栅化交给固定功能单元 |
| `sw/demo/car.cpp --shader` + `sw/kernels/car.S` | demo 2(另一条路): 逐像素 shader 版, 与上面**同一幅画** |
| `sw/demo/d3d.hpp` | 3D demo 的**公共框架**(header-only): 向量/矩阵/相机/网格/`Frame`(寄存器+上传+清屏+draw)/`View` |
| `sw/demo/cube.cpp` | demo 3: **3D 引擎**画 —— 旋转立方体, Y/X 双轴翻滚 |
| `sw/demo/pyramid.cpp` | demo 4: N 棱锥(RGB565 像素格式) |
| `sw/demo/blocks.cpp` | demo 5: 半透明方块场(alpha 混合 + 深度) |
| `sw/demo/split.cpp` | demo 6: 左右分屏对比**深度测试开/关**(一帧两次 draw + 裁剪框) |

驱动直接链接模拟器静态库 `sim/simulator/build/libsimu.a`,用与真实驱动相同的命令路径
(`LOAD_KERNEL` → 逐帧 `PARAMS/LAUNCH/WAIT` → 读回帧缓冲)

> 同一套 `anim.S` 也能在**真实 RTL** 上逐帧跑:`cd sim/run-sim && make demo`
> (SDL 窗口,32×32 画布)或 `make anim`(不开窗口,逐帧与参考模型对拍)。
> 参考模型一帧是毫秒级,RTL 仿真一帧要一秒左右 —— 差别在仿真速度,不在语义。

## demo.hpp: 公共框架

框架负责所有 demo 相同的部分:**选项解析、镜像加载(`LOAD_KERNEL`)、逐帧
`PARAMS → LAUNCH → WAIT` 循环、帧缓冲读回、`--ascii/--ppm-dir/--view` 三种显示、
统计与限速**。每个 demo 只填一个 `demo::Spec` 就拥有全部:

| Spec 字段 | 作用 |
|---|---|
| `image` / `w,h,warps` / `frames,fps` / `scale` | 默认值(均可被命令行覆盖) |
| `about` | 横幅与 `--help` 里的一句话说明 |
| `setup(Machine&)` | 预置: `Machine` 建好后、加载镜像前调用(如把精灵位图写进全局内存) |
| `check_canvas(w,h)` | 画布合法性: 返回空 = 合法,否则返回错误信息 |
| `params_for(FrameCtx)` | **每帧参数块**(与内核常量布局一一对应) |
| `verify(fb, params, ctx)` | 参考模型逐像素校验(空 = 不校验) |
| `extra_cmds(cp, ctx, err)` | **每帧的附加命令**: 在 LAUNCH 之后、WAIT 之前提交(2D 引擎命令走这里) |
| `image_override()` | 镜像替换(命令行没给 `--image` 时生效): `car --shader` 靠它切到另一个内核 |
| `custom_opt(opt, val)` | demo 特有选项(返回 1=已处理 / 0=不归我 / -1=错误) |
| `extra_usage` | 追加进 `--help` 的文本 |

`FrameCtx` 由框架填充:`frame`(帧号)、`w/h`(画布)、`warps`、`fb_base`。

**框架约定**(与 docs/CMDS.md 一致):

- 一帧 = `PARAMS(0, params)` → `LAUNCH(entry, warps, flags, signal_id=0)` → *(可选 `extra_cmds`)*
  → `WAIT(SEM[0] >= frame+1)`;`signal_id=0` 被框架占用: LAUNCH 完成时 `SEM[0] += 1`(§4.3),出错不打信号量;
- 2D 命令写在 `extra_cmds` 里(见 `car.cpp`): 它们排在 LAUNCH 之后 ⇒ 队列顺序天然保证"顶点算完再画",
  同时 `2D_DRAW` 还带上 `wait_id=0` 把依赖显式写出来(GFX.md §7.1);
- 驱动契约: stride 类参数必须严格等于 `warps*8`(各内核注释里都有说明);
- 驱动契约: 框架建好 CP 后立刻 `cp.set_submit_pad(64)` —— 每条命令补到 64B 边界(CMDS §2 的约定)。
  变长命令 + 4096B 的环, 不补齐时会在某一帧正好剩 4 字节, 而 `NOP` 至少 2 字(§6.1)⇒ 没有合法填法;
- 退出码: `0` 正常 / `1` 用法·命令错误 / `2` SM 架构错误 / `3` 画面校验不符;
- `DEMO_DEBUG=1` 环境变量: 首帧打印 entry/flags/常量区/命令流历史。

**新增 demo 的步骤**(以 foo 为例):

1. 写内核 `sw/kernels/foo.S`(常量区布局写进头注释);
2. 写驱动 `sw/demo/foo.cpp`: 参数块 (可选 + 参考模型) + 填 `Spec`,最后 `return demo::run(argc, argv, spec);`
3. `sim/simulator/Makefile` 里 `DEMOS += foo` 并仿照 anim/car 加一个运行入口;
4. `make foo [DEMO_ARGS=...]`。

## 通用命令行选项

所有 demo 共有(`--help` 里会追加各自 `extra_usage`):

```
--view / --ascii / --ppm-dir DIR / --scale N     显示方式(SDL2 / 终端真彩色 / PPM 序列)
--w N --h N / --warps N                          画布与 warp 数
--frames N(0 = 一直跑)/ --fps N(0 = 不限速)
--stats / --no-verify / --quiet
--log FILE --log-level trace                     命令级/指令级日志
--image FILE                                     内核镜像
```

```bash
cd sim/simulator
make demo                                  # 编译全部 demo(anim、car、cube、pyramid、blocks、split)
make anim DEMO_ARGS="--ascii --fps 20"     # 终端真彩色动画(SSH 里也能看)
make car  DEMO_ARGS="--view"               # 2D 引擎路径;按 ESC/关窗退出
make car-shader DEMO_ARGS="--ascii"        # 同一幅画, 但由逐像素 shader 算
make cube                                  # 3D 引擎: SDL 窗口里旋转的立方体(默认一直转)
make cube DEMO_ARGS="--ascii --frames 60"  # 没有图形环境时: 终端真彩色
make cube DEMO_ARGS="--rot 4 --rotx 3"     # 绕 Y 与绕 X **同时**转(Y/X 双轴翻滚)
make pyramid                               # RGB565 的 5 棱锥
make blocks                                # 半透明方块场(alpha 混合的顺序依赖)
make split                                 # 左右分屏: 左边深度测试正确, 右边 ALWAYS
ffmpeg -framerate 30 -i /tmp/frames/frame_%04d.ppm out.mp4    # PPM 序列合成视频
```

## car demo: 两种画法, 同一幅画

`make car`(默认)与 `make car-shader` 渲染的是**同一场景**,区别只在谁来画像素:

| | 默认(2D 引擎) | `--shader`(逐像素) |
|---|---|---|
| 内核 | `car_vtx.S`: 每个 lane 算一个顶点 | `car.S`: 每个线程算一批像素 |
| 每帧命令 | `PARAMS → LAUNCH → SET_REG → FILL → BLIT → DRAW → WAIT` | `PARAMS → LAUNCH → WAIT` |
| 背景(草地/公路/虚线) | `2D_FILL`(固定功能, 不占发射槽) | 每像素用 `setp` 拼条件 |
| 小车精灵 | `2D_BLIT` + 颜色键(`COLKEY_EN`) | 每像素 `ld.g` 精灵位图 + 透明键判断 |
| 车顶高光 | `2D_DRAW`(shader 算顶点 + 重心插值 + `SRC_OVER` 混合) | 无 |
| 参考模型 | 背景公式 + 精灵合成 + 高光几何(面积 = `body_w×body_h`) | 背景公式 + 精灵合成(全图逐像素) |
| 成本口径 | launch/顶点与引擎像素**分开计** | SM 发射槽（含像素计算） |

这就是 GFX.md §1 里"顶点由 shader 算、像素由 2D 引擎算"的分工示例。**不要把 demo 打印的周期
当作整帧成本**：它只覆盖 `PARAMS → LAUNCH` 的顶点阶段；2D 引擎的像素工作在同一份命令流里另计，
且占主口带宽。把两者直接相比会得到数量级上的错误结论（GFX §9.3）。
注意高光是**平色**的: 同色顶点经重心插值后逐像素为常量, demo 的参考模型才能精确对拍;
渐变的插值由 `make test` 的 `draw_blend` 用例守(GFX.md §5.4)。

`--shader` 路径与默认路径的背景/精灵像素**必须完全一致** —— 这不是巧合: 两条路用的
虚线相位(8px 实/8px 虚)、精灵位图与配色都来自同一个 `Scene` 结构, 参考模型也是同一份。

---

## cube demo: 3D 引擎(没有内核参与)

`make cube` 跑 `sw/demo/cube.cpp`:它**完全不启动 SM** —— host 自己做模型变换(Ry·Rx)、
相机平移和透视投影,把 36 个顶点(12 个三角形)的**齐次坐标**写进帧缓冲基址,
然后一条 `3D_DRAW` 交给 3D 引擎:透视除法、视口映射、背面剔除、深度测试/写入、
透视校正插值全在引擎里完成(GFX.md §10.5)。

```bash
make cube                                  # SDL 窗口,30 fps 一直转(ESC/关窗退出)
make cube DEMO_ARGS="--ascii --frames 60"  # 终端真彩色动画
make cube DEMO_ARGS="--frames 1 --dump /tmp/fb.txt --script /tmp/c.txt"   # 单帧 + 落盘 + 等价脚本
python3 sim/simulator/tests/gfx3d_ref.py --script /tmp/c.txt \
        --fb-base 0x10000000 --fb-words 3072 --out /tmp/ref.txt            # 参考模型
```

`--script` 写出的脚本可直接喂 `tests/gfx3d_ref.py` 对拍 —— 这正是 `run_tests.py` 第 ⑭ 节
"3D cube(32°/0°)" 两条用例做的事(每帧 3072 像素逐位一致)。

**剔除方向容易写反**:屏幕 Y 向下,所以"外向逆时针"的三角形在屏幕空间的有符号面积 `> 0`;
要用 `CULL_MODE=2`(丢 `area>0`)才剔掉背面。`--cull 0` 不剔除、`--cull 1` 会剔掉正面(能看见立方体的内壁)。

---

## 其它 3D demo: d3d.hpp + pyramid / blocks / split

`sw/demo/d3d.hpp` 把 3D demo 里与场景无关的部分收拢起来(与 `demo.hpp` 对 2D/内核 demo 的角色相同):

| 组件 | 作用 |
|---|---|
| `V3` / `Mat` / `rot_x/y/z` | 向量与 4×4 行主序矩阵(只做模型变换, 没有四元数) |
| `Cam{fov,near,far,dist}` + `project()` | 相机在 +z 轴上, 输出**裁剪空间齐次顶点**(`w = −z_view`) |
| `Tri` / `Mesh::box/quad` | 三角形与网格(顶点顺序必须外向逆时针) |
| `Frame` | 一个 3D 引擎的"画布": `configure()` 写 17 条寄存器、`upload/clear/draw_verts/flush`、`read_back`/`read_back_raw`、`write_script` |
| `View` / `report` | `--view/--ascii/--ppm-dir/--fps/--scale` 与统计行 |
| `emit_tri` / `build` | 双面法线光照(系数 0.45..1.0)后写入顶点缓冲 |

三个 demo 各演示引擎的一条特性:

| demo | 演示什么 | 关键寄存器/参数 |
|---|---|---|
| `pyramid` | **RGB565** 目标格式 + 棱锥面数可调(`--sides 3..12`) | `fmt=1`(帧缓冲按 2B/像素, `--fb-words` 要写一半) |
| `blocks` | **alpha 混合 + 深度**: 半透明方块透视叠加 | `blend=1`、`depth_test=LESS`、host 侧按 z 远→近排序 |
| `split` | **深度测试 A/B**: 左半 `LEQUAL`、右半 `ALWAYS`, 同一几何 | 一帧两次 `3D_DRAW` + `SCISSOR_*` + `clip_en=1` |

`split` 的两次 draw 走的是同一条队列 —— 每遍之前用 `3D_SET_REG` 改 `0x14`(深度函数)与
`0x34/0x3c`(裁剪框), 这要求 `3D_DRAW` 的 `flags` bit0 打开(**`clip_en`**): 不开的话裁剪框会被
忽略, 右半那遍(ALWAYS)会画到左半屏上。中缝那条 2 像素竖线是 **2D 引擎的 `2D_FILL`** ——
2D 与 3D 共用帧缓冲, 但 2D 引擎需要自己的 `FB_WIDTH/HEIGHT/STRIDE/FORMAT` 先写好。

三个 demo 的 `--dump/--script` 都能与 `tests/gfx3d_ref.py` 逐位对拍, `tests/run_tests.py`
的第 ⑦b 组用例(共 3 条)就是跑这个: `pyramid` 3456 字、`blocks` 3072 字、`split` 5376 字
(中缝两列由 2D 引擎画, 参考模型不画 ⇒ 跳过这两列比较)。
