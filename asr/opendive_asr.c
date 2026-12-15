// opendive-asr: OPENDIVE's on-device speech recognizer helper.
//
// Reads live audio (mono float32, 16 kHz, native endianness) from stdin, runs it through tinyasr
// (https://github.com/dkaraush/tinyasr) and prints tinyasr's events to stdout, one JSON array per line:
// "partial" (words not final yet), "commit" (final words), "eou" (end of turn at a pause) and "language".
// The OPENDIVE app starts it, writes the microphone into it and reads the lines.
//
// Usage: opendive-asr <model.tzf> <silero_vad.onnx> [langs, e.g. "en,ru"] [threads]
//
// This helper links tinyasr, so it is licensed GPL-3.0-or-later (see asr/README.md). It is a separate program
// from the OPENDIVE app, which talks to it only through pipes.
//
// Copyright (C) 2026 OPENDIVE contributors. This program is free software: you can redistribute it and/or modify
// it under the terms of the GNU General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY; see
// <https://www.gnu.org/licenses/>.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "tinyasr.h"

static unsigned char *slurp(const char *path, size_t *len) {
    FILE *file = fopen(path, "rb");
    if (file == NULL) return NULL;
    fseek(file, 0, SEEK_END);
    long size = ftell(file);
    fseek(file, 0, SEEK_SET);
    unsigned char *bytes = size > 0 ? malloc((size_t)size) : NULL;
    if (bytes == NULL || fread(bytes, 1, (size_t)size, file) != (size_t)size) {
        fclose(file);
        free(bytes);
        return NULL;
    }
    fclose(file);
    *len = (size_t)size;
    return bytes;
}

static void emit(const char *events) {
    if (events != NULL && strcmp(events, "[]") != 0) {
        fputs(events, stdout);
        fputc('\n', stdout);
        fflush(stdout);
    }
}

int main(int argc, char **argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: %s <model.tzf> <silero_vad.onnx> [langs] [threads]\n", argv[0]);
        return 2;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    size_t asr_len = 0, vad_len = 0;
    unsigned char *asr = slurp(argv[1], &asr_len), *vad = slurp(argv[2], &vad_len);
    if (asr == NULL || vad == NULL) {
        printf("[{\"type\":\"error\",\"detail\":\"cannot read the model files\"}]\n");
        return 1;
    }
    char err[512] = {0};
    tinyasr_models *models = tinyasr_load(asr, asr_len, vad, vad_len, err, sizeof err);
    free(asr);
    free(vad);
    if (models == NULL) {
        printf("[{\"type\":\"error\",\"detail\":\"model load failed: %s\"}]\n", err);
        return 1;
    }
    int threads = argc > 4 ? atoi(argv[4]) : 4;
    tinyasr_set_threads(models, (uint32_t)(threads > 0 ? threads : 1));
    const char *langs = argc > 3 && argv[3][0] != '\0' ? argv[3] : NULL;
    tinyasr_session *session = tinyasr_session_new(models, langs, NULL, NULL, 0, 0);

    printf("[{\"type\":\"ready\",\"chunk_ms\":%u,\"langs\":[", tinyasr_chunk_ms(models));
    for (uint32_t i = 0; i < tinyasr_lang_count(models); i++) printf("%s\"%s\"", i ? "," : "", tinyasr_lang(models, i));
    printf("]}]\n");
    fflush(stdout);

    // 20 ms of audio per push, as the microphone delivers it
    enum { STEP = 320 };
    float samples[STEP];
    size_t have = 0;
    for (;;) {
        ssize_t got = read(STDIN_FILENO, (char *)samples + have, sizeof samples - have);
        if (got <= 0) break;
        have += (size_t)got;
        if (have == sizeof samples) {
            emit(tinyasr_session_push(session, samples, STEP));
            have = 0;
        }
    }
    if (have >= sizeof(float)) emit(tinyasr_session_push(session, samples, have / sizeof(float)));
    emit(tinyasr_session_finish(session));
    tinyasr_session_free(session);
    tinyasr_free(models);
    return 0;
}
