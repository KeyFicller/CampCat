#include <jni.h>
#include <llama.h>

#include <algorithm>
#include <array>
#include <exception>
#include <memory>
#include <string>
#include <thread>
#include <vector>

namespace {
constexpr int context_size = 2048;
constexpr int batch_size = 64;
constexpr int max_output_tokens = 96;

std::string read_bytes(JNIEnv* env, jbyteArray bytes) {
    std::string value(env->GetArrayLength(bytes), '\0');
    env->GetByteArrayRegion(bytes, 0, value.size(), reinterpret_cast<jbyte*>(value.data()));
    return value;
}

struct Cancellation {
    JNIEnv* env;
    jobject session;
    jmethodID should_stop;

    bool stopped() const {
        return env->CallBooleanMethod(session, should_stop) || env->ExceptionCheck();
    }
};

auto load_model(const std::string& path, Cancellation& cancellation) {
    static const bool initialized = [] {
        // The Android APK statically links the CPU backend.
        llama_backend_init();
        return true;
    }();
    (void) initialized;
    auto model_params = llama_model_default_params();
    model_params.n_gpu_layers = 0;
    model_params.use_mmap = true;
    model_params.use_extra_bufts = false;
    model_params.progress_callback = [](float, void* data) {
        return !static_cast<Cancellation*>(data)->stopped();
    };
    model_params.progress_callback_user_data = &cancellation;
    return std::unique_ptr<llama_model, decltype(&llama_model_free)>(
        llama_model_load_from_file(path.c_str(), model_params), llama_model_free);
}

auto create_context(llama_model* model, bool embeddings = false) {
    auto params = llama_context_default_params();
    params.n_ctx = context_size;
    params.n_batch = batch_size;
    params.n_ubatch = batch_size;
    params.n_threads = params.n_threads_batch = std::clamp(std::thread::hardware_concurrency(), 1u, 4u);
    if (embeddings) {
        params.embeddings = true;
        params.pooling_type = LLAMA_POOLING_TYPE_NONE;
    }
    return std::unique_ptr<llama_context, decltype(&llama_free)>(llama_init_from_model(model, params), llama_free);
}

std::vector<llama_token> tokenize(const llama_vocab* vocab, const std::string& prompt, int capacity) {
    std::vector<llama_token> tokens(capacity);
    const auto count = llama_tokenize(vocab, prompt.data(), prompt.size(), tokens.data(), tokens.size(), false, true);
    if (count <= 0) return {};
    tokens.resize(count);
    return tokens;
}

std::string infer(const std::string& path, const std::string& prompt, const std::string& grammar,
                  Cancellation& cancellation) {
    const auto model = load_model(path, cancellation);
    if (!model || cancellation.stopped()) return {};

    const auto* vocab = llama_model_get_vocab(model.get());
    auto tokens = tokenize(vocab, prompt, context_size - max_output_tokens);
    if (tokens.empty()) return {};
    const auto count = static_cast<int>(tokens.size());
    const auto context = create_context(model.get());
    if (!context) return {};

    const std::unique_ptr<llama_sampler, decltype(&llama_sampler_free)> sampler(
        llama_sampler_chain_init(llama_sampler_chain_default_params()), llama_sampler_free);
    auto* constraint = llama_sampler_init_grammar(vocab, grammar.c_str(), "root");
    if (!constraint) return {};
    llama_sampler_chain_add(sampler.get(), constraint);
    llama_sampler_chain_add(sampler.get(), llama_sampler_init_greedy());

    for (int start = 0; start < count; start += batch_size) {
        if (cancellation.stopped()) return {};
        const auto batch = llama_batch_get_one(tokens.data() + start, std::min(batch_size, count - start));
        if (llama_decode(context.get(), batch) != 0) return {};
    }

    std::string output;
    for (int i = 0; i < max_output_tokens && !cancellation.stopped(); ++i) {
        auto token = llama_sampler_sample(sampler.get(), context.get(), -1);
        if (llama_vocab_is_eog(vocab, token)) return output;

        char piece[256];
        const int size = llama_token_to_piece(vocab, token, piece, sizeof(piece), 0, false);
        if (size < 0) return {};
        output.append(piece, size);
        if (llama_decode(context.get(), llama_batch_get_one(&token, 1)) != 0) return {};
    }
    return {};
}

struct FeatureBatch {
    llama_batch data = llama_batch_init(batch_size, 0, 1);
    ~FeatureBatch() { llama_batch_free(data); }
};

std::vector<float> extract_features(const std::string& path, const std::vector<std::string>& prompts,
                                    Cancellation& cancellation) {
    constexpr auto boundary = "<|im_end|>\n<|im_start|>assistant\n<think>";
    constexpr int feature_width = 2048;
    const auto model = load_model(path, cancellation);
    if (!model || cancellation.stopped() || llama_model_n_embd(model.get()) != feature_width) return {};
    const auto context = create_context(model.get(), true);
    if (!context) return {};
    const auto* vocab = llama_model_get_vocab(model.get());
    const auto memory = llama_get_memory(context.get());
    if (!memory) return {};

    std::vector<float> output;
    output.reserve(prompts.size() * 2 * feature_width);
    std::vector<llama_token> previous;
    FeatureBatch storage;
    auto& batch = storage.data;
    for (const auto& prompt : prompts) {
        const auto boundary_pos = prompt.rfind(boundary);
        if (boundary_pos == std::string::npos) return {};
        auto tokens = tokenize(vocab, prompt, context_size);
        const auto user = tokenize(vocab, prompt.substr(0, boundary_pos), context_size);
        if (tokens.empty() || user.empty() || user.size() >= tokens.size()) return {};
        const int question = static_cast<int>(user.size()) - 1;
        const int last = static_cast<int>(tokens.size()) - 1;

        // Retain only the shared prompt prefix, including when the second prompt drops dialogue history.
        const auto match = std::mismatch(tokens.begin(), tokens.end(), previous.begin(), previous.end());
        const int shared = std::min(question, static_cast<int>(match.first - tokens.begin()));
        if (!llama_memory_seq_rm(memory, 0, shared, -1)) return {};

        for (int start = shared; start <= last; start += batch_size) {
            if (cancellation.stopped()) return {};
            batch.n_tokens = std::min(batch_size, last + 1 - start);
            for (int i = 0; i < batch.n_tokens; ++i) {
                const int pos = start + i;
                batch.token[i] = tokens[pos];
                batch.pos[i] = pos;
                batch.n_seq_id[i] = 1;
                batch.seq_id[i][0] = 0;
                batch.logits[i] = pos == question || pos == last;
            }
            if (llama_decode(context.get(), batch) != 0) return {};
            for (const int position : std::array<int, 2>{question, last}) {
                if (position < start || position >= start + batch.n_tokens) continue;
                const auto* embedding = llama_get_embeddings_ith(context.get(), position - start);
                if (!embedding) return {};
                output.insert(output.end(), embedding, embedding + feature_width);
            }
        }
        previous = std::move(tokens);
    }
    return output;
}
} // namespace

extern "C" JNIEXPORT jbyteArray JNICALL
Java_com_campcat_edge_LocalSkillModel_nativeSelect(JNIEnv* env, jobject, jbyteArray path,
                                                   jbyteArray prompt, jbyteArray grammar, jobject session) {
    const auto session_class = env->GetObjectClass(session);
    const auto should_stop = env->GetMethodID(session_class, "shouldStop", "()Z");
    if (!should_stop) return nullptr;
    Cancellation cancellation{env, session, should_stop};
    try {
        const auto output = infer(read_bytes(env, path), read_bytes(env, prompt),
                                  read_bytes(env, grammar), cancellation);
        if (output.empty() || env->ExceptionCheck()) return nullptr;
        const auto result = env->NewByteArray(output.size());
        if (result) {
            env->SetByteArrayRegion(result, 0, output.size(), reinterpret_cast<const jbyte*>(output.data()));
        }
        return result;
    } catch (const std::exception&) {
        return nullptr;
    }
}

extern "C" JNIEXPORT jfloatArray JNICALL
Java_com_campcat_edge_LocalSkillModel_nativeFeatures(JNIEnv* env, jobject, jbyteArray path,
                                                     jobjectArray prompts, jobject session) {
    const auto session_class = env->GetObjectClass(session);
    const auto should_stop = env->GetMethodID(session_class, "shouldStop", "()Z");
    const auto count = env->GetArrayLength(prompts);
    if (!should_stop || count < 1 || count > 2) return nullptr;
    Cancellation cancellation{env, session, should_stop};
    try {
        std::vector<std::string> inputs;
        for (jsize i = 0; i < count; ++i) {
            auto prompt = static_cast<jbyteArray>(env->GetObjectArrayElement(prompts, i));
            if (!prompt) return nullptr;
            inputs.push_back(read_bytes(env, prompt));
            env->DeleteLocalRef(prompt);
        }
        if (env->ExceptionCheck()) return nullptr;
        const auto features = extract_features(read_bytes(env, path), inputs, cancellation);
        if (features.empty() || env->ExceptionCheck() || cancellation.stopped()) return nullptr;
        const auto result = env->NewFloatArray(static_cast<jsize>(features.size()));
        if (result) env->SetFloatArrayRegion(result, 0, static_cast<jsize>(features.size()), features.data());
        return result;
    } catch (const std::exception&) {
        return nullptr;
    }
}
