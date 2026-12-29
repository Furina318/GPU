#pragma once

#include <SDL.h>

namespace fe {

// 长时间运行的 RTL 也会在一帧中途轮询。只记录按键，等提交下一帧前再暂停。
class FrameControls {
public:
    bool poll() {
        SDL_Event e;
        while (SDL_PollEvent(&e)) {
            if (e.type == SDL_QUIT) return false;
            if (e.type != SDL_KEYDOWN || e.key.repeat) continue;
            switch (e.key.keysym.sym) {
                case SDLK_ESCAPE: return false;
                case SDLK_SPACE: paused_ = !paused_; step_ = false; break;
                case SDLK_RIGHT: paused_ = true; step_ = true; break;
            }
        }
        return true;
    }

    template<class Redraw>
    bool next(Redraw redraw) {
        while (poll()) {
            if (!paused_ || step_) { step_ = false; return true; }
            redraw();
            SDL_Delay(30);
        }
        return false;
    }

private:
    bool paused_ = false, step_ = false;
};

}  // namespace fe
