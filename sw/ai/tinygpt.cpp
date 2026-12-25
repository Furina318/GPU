#include "tinygpt.hpp"

#include <algorithm>
#include <cfenv>
#include <cmath>
#include <numeric>
#include <stdexcept>
#include <utility>

namespace tinygpt {

static Config checked(Config c) {
    if (c.layers <= 0 || c.layers > v1.layers || c.width <= 0 || c.width > v1.width ||
        c.heads <= 0 || c.width % c.heads || c.context <= 0 || c.context > v1.context)
        throw std::invalid_argument("unsupported model shape");
    return c;
}

Quantized quantize(const Floats& x, int cols) {
    if (cols <= 0 || x.size() % cols) throw std::invalid_argument("invalid row size");
    if (std::fegetround() != FE_TONEAREST) throw std::domain_error("expected nearest-even rounding");
    Quantized q;
    q.data.reserve(x.size());
    for (size_t i = 0; i < x.size(); i += cols) {
        float peak = 0;
        for (int j = 0; j < cols; ++j) {
            if (!std::isfinite(x[i+j])) throw std::domain_error("non-finite input");
            peak = std::max(peak, std::abs(x[i+j]));
        }
        float scale = peak == 0 ? 1.f : peak / 127.f;
        if (scale == 0) throw std::underflow_error("INT8 scale underflow");
        q.scales.push_back(scale);
        for (int j = 0; j < cols; ++j) {
            float v = std::nearbyint(x[i+j] / scale);  // 默认舍入模式为最近偶数
            q.data.push_back(int8_t(std::clamp(v, -127.f, 127.f)));
        }
    }
    return q;
}

Model::Model(Config config, std::istream& weights) : cfg(checked(config)) {
    const int d = cfg.width;
    const uint16_t endian = 1;
    static_assert(sizeof(float) == 4);
    if (*reinterpret_cast<const uint8_t*>(&endian) != 1)
        throw std::runtime_error("expected a little-endian host");

    auto read = [&](int count) {
        Floats v(count);
        if (!weights.read(reinterpret_cast<char*>(v.data()), count * sizeof(float)))
            throw std::runtime_error("truncated FP32 weights");
        for (float x : v)
            if (!std::isfinite(x)) throw std::runtime_error("non-finite weight");
        return v;
    };
    auto norm = [&]() { return Norm{read(d), read(d)}; };
    auto linear = [&](std::string name, int n, int k, bool bias = true) {
        Linear w{name, n, k, read(n*k), bias ? read(n) : Floats{}, {}};
        w.q = quantize(w.weight, k);
        return w;
    };
    embedding = linear("embedding", cfg.vocab, d, false);
    position = read(cfg.context*d);
    for (int l = 0; l < cfg.layers; ++l) {
        const auto prefix = "blocks." + std::to_string(l) + ".";
        blocks.push_back({norm(), norm(), linear(prefix+"qkv", 3*d, d),
                          linear(prefix+"out", d, d), linear(prefix+"up", 4*d, d),
                          linear(prefix+"down", d, 4*d)});
    }
    final_norm = norm();
    if (weights.peek() != std::istream::traits_type::eof())
        throw std::runtime_error("trailing FP32 weights");
}

Cache::Cache(Config config) : cfg(checked(config)), data(2*cfg.layers*cfg.context*cfg.width) {}

void Cache::reset() {
    length = 0;
    std::fill(data.begin(), data.end(), 0.f);
}

int Result::greedy() const {
    if (logits.empty()) throw std::logic_error("no logits");
    return int(std::max_element(logits.begin(), logits.end()) - logits.begin());
}

Sums host_gemm(const Linear& w, const Quantized& a) {
    if (a.data.size() != a.scales.size()*w.k || w.q.data.size() != size_t(w.n)*w.k)
        throw std::invalid_argument("bad INT8 operand size");
    Sums c(a.scales.size() * w.n);
    for (size_t i = 0; i < a.scales.size(); ++i)
        for (int j = 0; j < w.n; ++j)
            for (int k = 0; k < w.k; ++k)
                c[i*w.n+j] += int32_t(a.data[i*w.k+k]) * w.q.data[j*w.k+k];
    return c;
}

static Floats project(const Linear& w, const Floats& x, const Gemm& gemm) {
    const int m = int(x.size()) / w.k;
    Floats y(m*w.n);
    if (gemm) {
        auto a = quantize(x, w.k);
        auto c = gemm(w, a);
        if (c.size() != y.size()) throw std::runtime_error("bad GEMM shape: " + w.name);
        for (int i = 0; i < m; ++i)
            for (int j = 0; j < w.n; ++j)
                y[i*w.n+j] = (float(c[i*w.n+j]) * a.scales[i]) * w.q.scales[j];
    } else {
        for (int i = 0; i < m; ++i)
            for (int j = 0; j < w.n; ++j)
                y[i*w.n+j] = std::inner_product(x.begin()+i*w.k, x.begin()+(i+1)*w.k,
                                                w.weight.begin()+j*w.k, 0.f);
    }
    if (!w.bias.empty())
        for (int i = 0; i < m; ++i)
            for (int j = 0; j < w.n; ++j) y[i*w.n+j] += w.bias[j];
    return y;
}

// Four independent 32-channel tiles. Each lane owns columns i+8*j.
// Round every node in FP32 in the same order as sm/norm_tree.inc.
static float tree_sum128(const float* row) {
    float tile[4];
    for (int t = 0; t < 4; ++t) {
        const float* x = row + 32*t;
        float lane[8];
        for (int i = 0; i < 8; ++i)
            lane[i] = (x[i]+x[i+8]) + (x[i+16]+x[i+24]);
        for (int stride : {4, 2, 1})
            for (int i = 0; i < stride; ++i) lane[i] += lane[i+stride];
        tile[t] = lane[0];
    }
    return (tile[0]+tile[1]) + (tile[2]+tile[3]);
}

static Floats normalize(const Norm& ln, Floats x, NormOrder order) {
    const int d = int(ln.scale.size());
    const bool tree = order == NormOrder::Tree && d == 128 && x.size() == 128;
    for (size_t i = 0; i < x.size(); i += d) {
        float mean = (tree ? tree_sum128(x.data()) :
                      std::accumulate(x.begin()+i, x.begin()+i+d, 0.f)) / d;
        float squares[128];
        float var = 0;
        for (int j = 0; j < d; ++j) {
            x[i+j] -= mean;
            float square = x[i+j] * x[i+j];
            if (tree) squares[j] = square;
            else var += square;
        }
        if (tree) var = tree_sum128(squares);
        float inv = 1.f / std::sqrt(var / d + 1.e-5f);
        for (int j = 0; j < d; ++j)
            x[i+j] = x[i+j] * inv * ln.scale[j] + ln.bias[j];
    }
    return x;
}

// Independent scalar version of sm/exp.inc. Softmax and tanh only need x<=0.
float shader_exp(float x) {
    x = std::max(x, -80.f);
    const float n = std::nearbyint(x*1.4426950408889634f);
    const float r = (x-n*.693145751953125f)-n*1.428606765330187e-6f;
    float p = 1.f/5040;
    for (float c : {1.f/720, 1.f/120, 1.f/24, 1.f/6, .5f, 1.f, 1.f})
        p = std::fma(p, r, c);
    return std::ldexp(p, int(n));
}

float shader_tanh(float x) {
    const float a = shader_exp(-2.f*std::abs(x));
    return std::copysign((1.f-a)/(1.f+a), x);
}

static Floats attention(Cache& cache, int layer, const Floats& qkv, int rows, Math math) {
    const auto& cfg = cache.cfg;
    const int d = cfg.width, hdim = d / cfg.heads;
    Floats y(rows*d), scores(cfg.context);
    const float scale = 1.f / std::sqrt(float(hdim));
    for (int head = 0; head < cfg.heads; ++head) {
        float* key = cache.data.data() + (2*layer*cfg.heads + head)*cfg.context*hdim;
        float* value = key + cfg.context*d;
        for (int i = 0; i < rows; ++i) {
            const int pos = cache.length + i;
            const float* q = qkv.data() + i*3*d + head*hdim;
            std::copy_n(q+d, hdim, key + pos*hdim);
            std::copy_n(q+2*d, hdim, value + pos*hdim);
            for (int t = 0; t <= pos; ++t)
                scores[t] = std::inner_product(q, q+hdim, key + t*hdim, 0.f) * scale;
            const float peak = *std::max_element(scores.begin(), scores.begin()+pos+1);
            float sum = 0;
            for (int t = 0; t <= pos; ++t) {
                scores[t] = math == Math::Shader ? shader_exp(scores[t]-peak) : std::exp(scores[t]-peak);
                sum += scores[t];
            }
            for (int t = 0; t <= pos; ++t) {
                const float p = scores[t] / sum;
                for (int j = 0; j < hdim; ++j)
                    y[i*d+head*hdim+j] += p * value[t*hdim+j];
            }
        }
    }
    return y;
}

Result forward(const Model& model, Cache& cache, const std::vector<int>& ids,
               const Gemm& gemm, Math math, NormOrder order) {
    const auto& cfg = model.cfg;
    if (cache.cfg.layers != cfg.layers || cache.cfg.heads != cfg.heads ||
        cache.cfg.context != cfg.context || cache.cfg.width != cfg.width)
        throw std::invalid_argument("incompatible cache");
    if (ids.empty() || cache.length < 0 || cache.length >= cfg.context ||
        ids.size() > size_t(cfg.context - cache.length))
        throw std::invalid_argument("empty or overflowing input");
    for (int id : ids)
        if (id < 0 || id >= cfg.vocab) throw std::invalid_argument("invalid token ID");

    const int d = cfg.width, rows = int(ids.size());
    const auto& emb = model.embedding;
    Floats x(rows*d);
    for (int i = 0; i < rows; ++i) {
        for (int j = 0; j < d; ++j) {
            const int idx = ids[i]*d + j;
            const float token = gemm ? emb.q.data[idx] * emb.q.scales[ids[i]] : emb.weight[idx];
            x[i*d+j] = token + model.position[(cache.length+i)*d+j];
        }
    }

    Result result;
    for (int l = 0; l < cfg.layers; ++l) {
        const auto& b = model.blocks[l];
        auto input = normalize(b.ln1, x, order);
        auto qkv = project(b.qkv, input, gemm);
        auto attn = project(b.out, attention(cache, l, qkv, rows, math), gemm);
        if (l == 0) {
            result.qkv_input = std::move(input);
            result.qkv_output = std::move(qkv);
        }
        for (size_t i = 0; i < x.size(); ++i) x[i] += attn[i];
        auto ff = project(b.up, normalize(b.ln2, x, order), gemm);
        for (float& v : ff) {
            const float arg = .79788456f*(v + .044715f*v*v*v);
            v = .5f*v*(1.f + (math == Math::Shader ? shader_tanh(arg) : std::tanh(arg)));
        }
        auto down = project(b.down, ff, gemm);
        for (size_t i = 0; i < x.size(); ++i) x[i] += down[i];
        result.hidden.push_back(x);
    }
    auto last = normalize(model.final_norm, Floats(x.end()-d, x.end()), order);
    result.logits = project(emb, last, gemm);
    cache.length += rows;
    return result;
}

}  // namespace tinygpt
