#pragma once

#include <cstdint>
#include <functional>
#include <istream>
#include <string>
#include <vector>

namespace tinygpt {

using Floats = std::vector<float>;
using Sums = std::vector<int32_t>;

struct Config {
    int layers, width, heads, context;
    static constexpr int vocab = 1024;
};
inline constexpr Config debug{1, 32, 2, 16}, v1{4, 128, 4, 128};

struct Quantized {
    std::vector<int8_t> data;
    Floats scales;  // 每个连续行一个比例
};
Quantized quantize(const Floats& x, int cols);

struct Linear {
    std::string name;
    int n, k;  // W[N,K]，每行对应一个输出通道
    Floats weight, bias;
    Quantized q;
};
struct Norm { Floats scale, bias; };
struct Block {
    Norm ln1, ln2;
    Linear qkv, out, up, down;
};
struct Model {
    Config cfg;
    Linear embedding;  // 与无偏置 LM head 共享
    Floats position;
    std::vector<Block> blocks;
    Norm final_norm;
    Model(Config config, std::istream& weights);
};

struct Cache {
    explicit Cache(Config config);
    void reset();
    Config cfg;
    int length = 0;
    Floats data;  // [layer, K/V, head, position, head_dim]
};

struct Result {
    std::vector<Floats> hidden;  // 每层本次追加的所有行
    Floats qkv_input, qkv_output;  // 首层投影对拍样例
    Floats logits;               // 只投影最后一行
    int greedy() const;
};

// 未指定 GEMM 时全程使用 FP32。给出后端时嵌入与线性层改用 W8A8。
using Gemm = std::function<Sums(const Linear&, const Quantized&)>;
Sums host_gemm(const Linear& w, const Quantized& a);
// Native is the original libm baseline. Shader reproduces the SM polynomial
// and operation order for offline differential tests only.
enum class Math { Native, Shader };
enum class NormOrder { Strict, Tree };  // Tree applies only to single 128-wide rows.
float shader_exp(float x);
float shader_tanh(float x);
Result forward(const Model& model, Cache& cache, const std::vector<int>& ids,
               const Gemm& gemm = {}, Math math = Math::Native,
               NormOrder order = NormOrder::Strict);

}  // namespace tinygpt
