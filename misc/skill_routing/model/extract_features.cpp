#include "llama.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <memory>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <thread>
#include <vector>

static std::vector<llama_token> tokenize(const llama_vocab * vocab, const std::string & text) {
    std::vector<llama_token> tokens(text.size() + 1);
    const auto count = llama_tokenize(vocab, text.data(), text.size(), tokens.data(), tokens.size(), false, true);
    if (count <= 0) {
        throw std::runtime_error("Tokenization failed");
    }
    tokens.resize(count);
    return tokens;
}

static double milliseconds(std::chrono::steady_clock::duration duration) {
    return std::chrono::duration<double, std::milli>(duration).count();
}

static double cpu_seconds(const timeval & time) {
    return static_cast<double>(time.tv_sec) + static_cast<double>(time.tv_usec) / 1e6;
}

static int execute(const char * model_path, const char * input_path, const char * output_path, bool cpu_only) {
    using std::chrono::steady_clock;
    const auto start = steady_clock::now();
    if (cpu_only) {
        llama_backend_init();
    }
    auto model_params = llama_model_default_params();
    model_params.n_gpu_layers = cpu_only ? 0 : 99;
    if (cpu_only) {
        model_params.use_mmap = true;
        model_params.use_extra_bufts = false;
    }
    std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file(model_path, model_params), llama_model_free);
    if (!model) {
        throw std::runtime_error("Model load failed");
    }
    const auto loaded = steady_clock::now();
    auto params = llama_context_default_params();
    params.n_ctx = 2048;
    params.n_batch = params.n_ubatch = cpu_only ? 64 : 512;
    params.n_threads = params.n_threads_batch = cpu_only ? std::clamp(std::thread::hardware_concurrency(), 1u, 4u) : 4;
    params.embeddings = true;
    params.pooling_type = LLAMA_POOLING_TYPE_NONE;
    std::unique_ptr<llama_context, decltype(&llama_free)> ctx(
        llama_init_from_model(model.get(), params), llama_free);
    if (!ctx) {
        throw std::runtime_error("Context creation failed");
    }
    llama_memory_t memory = llama_get_memory(ctx.get());
    const llama_vocab * vocab = llama_model_get_vocab(model.get());
    const int dim = llama_model_n_embd(model.get());
    llama_batch batch = llama_batch_init(params.n_batch, 0, 1);
    std::ifstream in(input_path, std::ios::binary);
    std::ofstream out(output_path, std::ios::binary);
    if (!in || !out) {
        throw std::runtime_error("Could not open input or output");
    }
    const std::string marker = "<|im_end|>\n<|im_start|>assistant\n<think>";
    std::vector<llama_token> previous;
    std::size_t rows = 0;
    std::vector<float> features(2 * dim);
    for (uint32_t size; in.read(reinterpret_cast<char *>(&size), sizeof(size));) {
        if (size == 0 || size > (1U << 16)) {
            throw std::runtime_error("Prompt size out of range");
        }
        std::string prompt(size, '\0');
        if (!in.read(prompt.data(), size)) {
            throw std::runtime_error("Truncated input");
        }
        const auto end_of_question = prompt.rfind(marker);
        if (end_of_question == std::string::npos) {
            throw std::runtime_error("Missing non-thinking output boundary");
        }
        auto tokens = tokenize(vocab, prompt);
        const int question_pos = tokenize(vocab, prompt.substr(0, end_of_question)).size() - 1;
        const int last_pos = tokens.size() - 1;
        if (question_pos < 0 || question_pos >= last_pos || tokens.size() > params.n_ctx) {
            throw std::runtime_error("Invalid prompt token bounds");
        }
        int shared = std::mismatch(tokens.begin(), tokens.end(), previous.begin(), previous.end()).first - tokens.begin();
        shared = std::min(shared, question_pos);
        if (!llama_memory_seq_rm(memory, 0, shared, -1)) {
            throw std::runtime_error("Could not clear stale key-value rows");
        }

        for (int start = shared; start <= last_pos;) {
            int limit = std::min(start + static_cast<int>(params.n_batch), last_pos + 1);
            batch.n_tokens = limit - start;
            for (int i = 0; i < batch.n_tokens; ++i) {
                const int pos = start + i;
                batch.token[i] = tokens[pos];
                batch.pos[i] = pos;
                batch.n_seq_id[i] = 1;
                batch.seq_id[i][0] = 0;
                batch.logits[i] = pos == question_pos || pos == last_pos;
            }
            if (llama_decode(ctx.get(), batch) != 0) {
                throw std::runtime_error("Model could not encode prompt");
            }
            const std::array<int, 2> positions {question_pos, last_pos};
            for (int i = 0; i < 2; ++i) {
                if (positions[i] < start || positions[i] >= limit) {
                    continue;
                }
                const auto * value = llama_get_embeddings_ith(ctx.get(), positions[i] - start);
                if (!value) {
                    throw std::runtime_error("Hidden state is missing");
                }
                std::copy(value, value + dim, features.begin() + i * dim);
            }
            start = limit;
        }
        out.write(reinterpret_cast<const char *>(features.data()), features.size() * sizeof(float));
        previous = std::move(tokens);
        if (++rows % 128 == 0) {
            std::cerr << "Extracted " << rows << " rows\n";
        }
    }
    llama_batch_free(batch);
    std::cerr << "Extracted " << rows << " total rows (" << dim << " dimensions each)\n";
    if (cpu_only) {
        rusage usage{};
        if (getrusage(RUSAGE_SELF, &usage) != 0) {
            throw std::runtime_error("Cannot read CPU usage");
        }
        const auto peak_rss = usage.ru_maxrss;
#if defined(__APPLE__)
        const double peak_rss_mib = peak_rss / (1024.0 * 1024.0);
#else
        const double peak_rss_mib = peak_rss / 1024.0;
#endif
        std::cout << "{\"threads\":" << params.n_threads
                  << ",\"prompts\":" << rows
                  << ",\"wall_ms\":" << milliseconds(steady_clock::now() - start)
                  << ",\"load_ms\":" << milliseconds(loaded - start)
                  << ",\"cpu_seconds\":" << cpu_seconds(usage.ru_utime) + cpu_seconds(usage.ru_stime)
                  << ",\"peak_rss_mib\":" << peak_rss_mib << "}\n";
    }
    return out ? 0 : 1;
}

int main(int argc, char ** argv) {
    if (argc != 4 && !(argc == 5 && std::string(argv[4]) == "--cpu")) {
        std::cerr << "Usage: hidden MODEL PROMPTS.bin FEATURES.bin [--cpu]\n";
        return 2;
    }
    try {
        return execute(argv[1], argv[2], argv[3], argc == 5);
    } catch (const std::exception & e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
