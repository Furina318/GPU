// sw/demo/gfx2d.cpp —— 2D 引擎 demo: 精灵队列(纯 2D 程序, 不跑 shader 内核)
//
// 这是仓库里第一个**完全由 2D 引擎画出来**的应用程序: 一帧里没有 PARAMS/LAUNCH,
// 只有 2D 命令(SET_REG / FILL / BLIT / FLUSH)。和清单用例(gfx2d_ops / hybrid_frame)
// 的区别: 清单是"一份静态测试描述", 这里是"逐帧推进的程序"——精灵来回移动、颜色随帧
// 变化、每帧用独立 CPU 参考模型逐像素校验。
//
// 场景、命令序列、参考模型都定义在 gfx2d_scene.h 里, RTL 测试台(sim/run-sim 的
// --scene gfx2d)用的是同一份实现: 所以"模拟器上看到的画面"和"RTL 上看到的画面"必须一致。
//
// 用法:
//   ./build/gfx2d                       # 默认 60 帧, 逐帧校验, 只打印统计
//   ./build/gfx2d --view                # SDL 窗口(SDL2 可用时)
//   ./build/gfx2d --ppm-dir /tmp/out    # 每帧写 PPM
//   ./build/gfx2d --ascii --frames 20
//   ./build/gfx2d --no-verify           # 关掉参考模型校验
#include "demo.hpp"

#include "driver/cmd_builder.h"
#include "gfx2d_scene.h"

int main(int argc, char** argv)
{
    demo::Spec spec;
    spec.image  = "";   // 纯 2D: 不加载内核
    spec.w      = 64;
    spec.h      = 48;
    spec.frames = 60;
    spec.fps    = 30;
    spec.about  = "2D 引擎 demo: 精灵队列(FILL/BLIT/颜色键/翻转/scissor), 纯 2D 命令, 无 shader";

    const std::vector<uint32_t> sprite = gfx2d_scene::make_sprite();

    // 精灵位图写进全局内存(BLIT 从全局内存读源数据)
    spec.setup = [sprite](simu::Machine& gpu) {
        const uint32_t base = gfx2d_scene::spr_addr(gpu.fb_base);
        for (uint32_t i = 0; i < sprite.size(); ++i) gpu.mem.st_global(base + i * 4, sprite[i]);
    };

    // 一帧 = gfx2d_scene::frame_cmds() 里那串 2D 命令
    spec.extra_cmds = [](simu::CommandProcessor& cp, const demo::FrameCtx& ctx, std::string* err) {
        const gfx2d_scene::Scene sc = gfx2d_scene::Scene::for_size(ctx.w, ctx.h);
        for (const gfx2d_scene::Cmd& c : gfx2d_scene::frame_cmds(sc, ctx.frame, ctx.fb_base))
            if (!cp.submit_2d(c.op, c.args, c.sig, simu::SEM_NONE, err)) return false;
        return true;
    };

    // 参考模型: 同样的画面在 CPU 上重画一遍
    spec.verify = [sprite](const std::vector<uint32_t>& fb, const std::vector<uint32_t>&,
                           const demo::FrameCtx& ctx) {
        gfx2d_scene::Ref ref(gfx2d_scene::Scene::for_size(ctx.w, ctx.h));
        const auto& want = ref.render(ctx.frame, sprite);
        return gfx2d_scene::diff(want, fb, uint32_t(ctx.w), ctx.frame) == 0;
    };

    return demo::run(argc, argv, spec);
}
