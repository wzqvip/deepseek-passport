#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define PASSPORT_PROVIDER_BOUNDARY "passport-audio-7e32"
#define PASSPORT_PROVIDER_PCM_MAX 96000u
#define PASSPORT_PROVIDER_HEAP_RESERVE 80000u
bool passport_provider_endpoint(const char *base, const char *suffix, char *out, size_t size);
bool passport_provider_stt_prefix(const char *model, char *out, size_t size);
const char *passport_provider_stt_suffix(void);
void passport_provider_wav(uint8_t out[44], size_t pcm_bytes);
bool passport_provider_tts_body(const char *model, const char *voice, const char *text,
                                char *out, size_t size);
size_t passport_provider_record_capacity(size_t free_heap, size_t largest);
// MIME allowlist only; does not prove actual PCM encoding or sample rate.
bool passport_provider_pcm_content_type(const char *content_type);
// `thinking_off` adds `"thinking":{"type":"disabled"}`. DeepSeek's own API turns thinking on by
// default, and a reasoning model spends the 256-token budget on `reasoning_content`, leaving
// `content` empty — the "reply with no reply" seen on the device on 2026-10-31.
bool passport_provider_chat_body(const char *model, const char *prompt,
    const char *previous_prompt, const char *previous_reply, bool thinking_off,
    char *out, size_t size);
// True only for DeepSeek's official endpoint, the one host whose documented parameter this is.
// Other OpenAI-compatible hosts spell the switch differently, so nothing is sent to them.
bool passport_provider_thinking_off(const char *base_url);

typedef enum {
    PASSPORT_ANSWER_OK = 0,
    PASSPORT_ANSWER_TRUNCATED,      // `content` was longer than the buffer; what fits is kept
    PASSPORT_ANSWER_THINKING_ONLY,  // `content` empty, `reasoning_content` not: budget spent thinking
    PASSPORT_ANSWER_EMPTY,          // neither field carries text
    PASSPORT_ANSWER_UNREADABLE,     // not a chat completion this decoder understands
} passport_answer_t;
// Read the answer out of a chat completion. `content` is the only field ever shown: a model's
// reasoning is not its answer, so THINKING_ONLY is reported rather than papered over.
passport_answer_t passport_provider_chat_answer(const char *json, size_t len, char *out, size_t size);
