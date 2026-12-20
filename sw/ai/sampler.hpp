#pragma once

#include "tinygpt.hpp"

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <random>
#include <stdexcept>

namespace tinygpt {

// Sampling happens on the host after the device completes a forward pass.
// Keep the random stream and the actual prefix local to one request.
class Sampler {
    double temperature = 0, top_p = 1;
    size_t ngram = 0;
    std::mt19937 rng;
    std::vector<int> history;

public:
    Sampler(const std::filesystem::path& dir, const std::vector<int>& prompt)
        : history(prompt) {
        auto path = dir / "sampling.txt";
        if (!std::filesystem::exists(path)) return;
        std::ifstream f(path);
        int64_t seed;
        if (!(f >> temperature >> top_p >> seed >> ngram) ||
            !std::isfinite(temperature) || temperature < 0 ||
            !(top_p > 0 && top_p <= 1) || (temperature == 0 && top_p != 1) ||
            seed < 0 || seed > UINT32_MAX || ngram > size_t(v1.context) ||
            (f >> std::ws && f.peek() != EOF))
            throw std::invalid_argument("invalid sampling.txt: temperature top_p seed ngram");
        rng.seed(uint32_t(seed));
    }

    int pick(const Floats& logits) {
        if (!temperature && !ngram)
            return int(std::max_element(logits.begin(), logits.end()) - logits.begin());
        std::vector<bool> blocked(logits.size());
        if (ngram && history.size() >= ngram) {
            auto suffix = history.end() - (ngram-1);
            for (auto it=history.begin(); it<suffix; ++it)
                if (std::equal(suffix, history.end(), it)) blocked[it[ngram-1]] = true;
        }
        std::vector<int> ids;
        for (size_t i=0; i<logits.size(); ++i)
            if (!blocked[i]) ids.push_back(int(i));
        if (ids.empty()) throw std::runtime_error("no permitted token");
        std::sort(ids.begin(), ids.end(), [&](int a, int b) {
            return logits[a] == logits[b] ? a < b : logits[a] > logits[b];
        });
        int id = ids.front();
        if (temperature) {
            // Unnormalized cumulative mass. A raw MT word gives the same
            // draw on both backends without depending on library distributions.
            std::vector<double> cdf;
            double mass = 0;
            for (int i : ids) {
                mass += std::exp((double(logits[i]) - logits[id]) / temperature);
                cdf.push_back(mass);
            }
            auto last = std::lower_bound(cdf.begin(), cdf.end(), top_p*mass);
            double draw = std::ldexp(double(rng()), -32) * *last;
            id = ids[std::upper_bound(cdf.begin(), last+1, draw) - cdf.begin()];
        }
        history.push_back(id);
        return id;
    }
};

}  // namespace tinygpt
