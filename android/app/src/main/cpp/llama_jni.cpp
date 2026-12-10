#include <jni.h>
#include <llama.h>

#include <algorithm>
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

std::string infer(const std::string& path, const std::string& prompt, const std::string& grammar,
                  Cancellation& cancellation) {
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
    const std::unique_ptr<llama_model, decltype(&llama_model_free)> model(
        llama_model_load_from_file(path.c_str(), model_params), llama_model_free);
    if (!model || cancellation.stopped()) return {};

    const auto* vocab = llama_model_get_vocab(model.get());
    std::vector<llama_token> tokens(context_size - max_output_tokens);
    const int count = llama_tokenize(vocab, prompt.data(), prompt.size(), tokens.data(),
                                     tokens.size(), false, true);
    if (count <= 0) return {};

    auto params = llama_context_default_params();
    params.n_ctx = context_size;
    params.n_batch = batch_size;
    params.n_ubatch = batch_size;
    params.n_threads = params.n_threads_batch = std::clamp(std::thread::hardware_concurrency(), 1u, 4u);
    const std::unique_ptr<llama_context, decltype(&llama_free)> context(
        llama_init_from_model(model.get(), params), llama_free);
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
