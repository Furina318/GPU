// SDL owns the native event ABI. The Python controller supplies ARGB8888
// pixels and consumes UTF-8 input, never SDL structs or platform key codes.
#include <SDL.h>
#include <cstdio>
#include <string>
#include <vector>

namespace {
SDL_Window* window;
SDL_Renderer* renderer;
SDL_Texture* texture;
int width, height;

int fail(const char* what) {
    std::fprintf(stderr,"%s: %s\n",what,SDL_GetError());
    return -1;
}
}

extern "C" {
void monitor_close() {
    SDL_StopTextInput();
    SDL_DestroyTexture(texture);
    SDL_DestroyRenderer(renderer);
    SDL_DestroyWindow(window);
    texture = nullptr;
    renderer = nullptr;
    window = nullptr;
    SDL_Quit();
}

int monitor_open(int w, int h, int scale, int fullscreen) {
    if (SDL_Init(SDL_INIT_VIDEO)) return fail("SDL_Init");
    width=w;
    height=h;
    SDL_SetHint(SDL_HINT_RENDER_SCALE_QUALITY,"nearest");
    window = SDL_CreateWindow("miniGPU", SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED,
                              w*scale, h*scale, SDL_WINDOW_RESIZABLE |
                              (fullscreen ? SDL_WINDOW_FULLSCREEN_DESKTOP : 0));
    if (!window) return fail("SDL_CreateWindow");
    SDL_SetWindowMinimumSize(window,w,h);
    renderer = SDL_CreateRenderer(window,-1,SDL_RENDERER_ACCELERATED);
    if (!renderer) renderer = SDL_CreateRenderer(window,-1,SDL_RENDERER_SOFTWARE);
    if (!renderer) return fail("SDL_CreateRenderer");
    if (SDL_RenderSetLogicalSize(renderer,w,h)) return fail("SDL_RenderSetLogicalSize");
    texture = SDL_CreateTexture(renderer,SDL_PIXELFORMAT_ARGB8888,SDL_TEXTUREACCESS_STREAMING,w,h);
    if (!texture) return fail("SDL_CreateTexture");
    SDL_StartTextInput();
    return 0;
}

int monitor_update(const Uint32* pixels, int x, int y, int w, int h) {
    if (x<0 || y<0 || w<1 || h<1 || x>width-w || y>height-h) return -1;
    SDL_Rect rect{x,y,w,h};
    if (SDL_UpdateTexture(texture,&rect,pixels+y*width+x,width*4) ||
        SDL_RenderClear(renderer) || SDL_RenderCopy(renderer,texture,nullptr,nullptr))
        return fail("SDL draw");
    SDL_RenderPresent(renderer);
    return 0;
}

// Test the rendered texture, including channel order and partial updates.
int monitor_check(const Uint32* pixels) {
    int w,h;
    if (SDL_GetRendererOutputSize(renderer,&w,&h) || w!=width || h!=height) return -1;
    std::vector<Uint32> actual(w*h);
    if (SDL_RenderCopy(renderer,texture,nullptr,nullptr) ||
        SDL_RenderReadPixels(renderer,nullptr,SDL_PIXELFORMAT_ARGB8888,actual.data(),w*4))
        return fail("SDL_RenderReadPixels");
    for (int i=0; i<w*h; ++i) if (actual[i]!=pixels[i]) return -1;
    return 0;
}

// Text is prefixed with '+', other events are named controls.
const char* monitor_event(int timeout) {
    static std::string result;
    SDL_Event e;
    if (!SDL_WaitEventTimeout(&e,timeout)) return "";
    if (e.type==SDL_QUIT) return "quit";
    if (e.type==SDL_WINDOWEVENT && (e.window.event==SDL_WINDOWEVENT_EXPOSED ||
        e.window.event==SDL_WINDOWEVENT_SIZE_CHANGED)) return "draw";
    if (e.type==SDL_TEXTINPUT) {
        result = std::string("+")+e.text.text;
        return result.c_str();
    }
    if (e.type!=SDL_KEYDOWN) return "";
    auto key=e.key.keysym.sym;
    if (e.key.keysym.mod & KMOD_CTRL) {
        if (key==SDLK_u) return "clear";
        if (key==SDLK_v && !e.key.repeat) {
            char* data=SDL_GetClipboardText();
            if (data) {
                result=std::string("+")+data;
                SDL_free(data);
                return result.c_str();
            }
        }
        return "";
    }
    switch (key) {
    case SDLK_LEFT: return "left";
    case SDLK_RIGHT: return "right";
    case SDLK_HOME: return "home";
    case SDLK_END: return "end";
    case SDLK_DELETE: return "del";
    case SDLK_BACKSPACE: return "back";
    }
    if (e.key.repeat) return "";
    switch (key) {
    case SDLK_ESCAPE: return "escape";
    case SDLK_KP_ENTER:
    case SDLK_RETURN: return "run";
    case SDLK_F11:
        if (SDL_SetWindowFullscreen(window,(SDL_GetWindowFlags(window)&SDL_WINDOW_FULLSCREEN)
                                    ? 0 : SDL_WINDOW_FULLSCREEN_DESKTOP)) fail("SDL fullscreen");
        return "draw";
    }
    return "";
}
}
