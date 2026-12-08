#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
#include "mxc.h"
#include "arm_math.h"
#include "arm_const_structs.h"

#include "cnn.h"
#include "softmax.h"
#include "sampledata.h"
#include "melfilterbank.h"

// ======================================================
// Model input settings
// ======================================================
#define SAMPLE_RATE        16000
#define N_FFT              1024
#define HOP_LENGTH         256
#define N_MELS             128
#define MEL_SPEC_WIDTH     128
#define NUM_FREQ_BINS      (N_FFT/2 + 1)

#define CHANNELS           2   // Mel + Delta

// ======================================================
// FFT buffers
// ======================================================
static arm_rfft_fast_instance_f32 fft_instance;
static float32_t fft_buffer[N_FFT];
static float32_t fft_pow[NUM_FREQ_BINS];
static float32_t hann_win[N_FFT];

// Mel row storage for building delta
static float32_t mel_history[N_MELS][MEL_SPEC_WIDTH];

// CNN input buffer for 2 channels
static uint8_t cnn_input[CHANNELS][N_MELS * MEL_SPEC_WIDTH];

// ======================================================
volatile uint32_t cnn_time = 0;

// ISR for CNN done
// void CNN_ISR(void)
// {
//     cnn_time = 1;
// }

// ======================================================
// Hann window init
// ======================================================
static void init_hann(void)
{
    for (int i = 0; i < N_FFT; i++)
        hann_win[i] = 0.5f - 0.5f * cosf(2 * M_PI * i / (N_FFT - 1));
}

// ======================================================
// Compute Mel for one frame (float mel_out[128])
// ======================================================
static void compute_mel_frame(const float32_t *fft_pow, float32_t *mel_out)
{
    memset(mel_out, 0, sizeof(float32_t) * N_MELS);

    for (int k = 0; k < NUM_FREQ_BINS; k++) {
        float32_t p = fft_pow[k];
        for (int m = 0; m < N_MELS; m++) {
            int16_t w = MEL_FILTERBANK[k][m];
            if (w)
                mel_out[m] += p * ((float32_t)w / MEL_FILTERBANK_SCALE);
        }
    }

    for (int m = 0; m < N_MELS; m++)
        mel_out[m] = logf(mel_out[m] + 1e-9f);
}

// ======================================================
// Compute delta for one frame: Δ = (next - prev)/2
// ======================================================
static void compute_delta_frame(int t, float32_t *delta_out)
{
    for (int m = 0; m < N_MELS; m++) {
        float32_t prev = (t == 0) ? mel_history[m][0] : mel_history[m][t - 1];
        float32_t next = (t == MEL_SPEC_WIDTH - 1) ? mel_history[m][t] : mel_history[m][t + 1];
        delta_out[m] = (next - prev) * 0.5f;
    }
}

// ======================================================
// Normalize mel or delta row to [0,255]
// ======================================================
static inline uint8_t norm255(float32_t v, float32_t minv, float32_t maxv)
{
    float32_t r = (v - minv) / (maxv - minv + 1e-6f);
    r = fminf(1.0f, fmaxf(0.0f, r));
    return (uint8_t)(255.0f * r);
}

// ======================================================
// PREPROCESSING PIPELINE (mel + delta → cnn_input[][])
// ======================================================
static void preprocess_audio(const int16_t *audio, int length)
{
    int num_frames = (length - N_FFT) / HOP_LENGTH + 1;
    if (num_frames > MEL_SPEC_WIDTH)
        num_frames = MEL_SPEC_WIDTH;

    // Phase 1: Compute and store Mel rows
    float32_t mel_row[N_MELS];

    float32_t global_min = 1e9, global_max = -1e9;
    float32_t d_min = 1e9, d_max = -1e9;

    for (int t = 0; t < num_frames; t++) {

        // Window + FFT
        int start = t * HOP_LENGTH;
        for (int i = 0; i < N_FFT; i++)
            fft_buffer[i] = (audio[start + i] / 32768.0f) * hann_win[i];

        arm_rfft_fast_f32(&fft_instance, fft_buffer, fft_buffer, 0);

        // Power spectrum
        fft_pow[0] = fft_buffer[0] * fft_buffer[0];
        fft_pow[N_FFT/2] = fft_buffer[1] * fft_buffer[1];
        for (int k = 1; k < N_FFT/2; k++) {
            float re = fft_buffer[2*k];
            float im = fft_buffer[2*k+1];
            fft_pow[k] = re*re + im*im;
        }

        // Compute Mel row
        compute_mel_frame(fft_pow, mel_row);

        // Store for delta
        for (int m = 0; m < N_MELS; m++)
            mel_history[m][t] = mel_row[m];

        // Track range
        for (int m = 0; m < N_MELS; m++) {
            if (mel_row[m] < global_min) global_min = mel_row[m];
            if (mel_row[m] > global_max) global_max = mel_row[m];
        }
    }

    // Phase 2: Compute delta and track delta min/max
    float32_t delta_row[N_MELS];
    for (int t = 0; t < num_frames; t++) {
        compute_delta_frame(t, delta_row);
        for (int m = 0; m < N_MELS; m++) {
            if (delta_row[m] < d_min) d_min = delta_row[m];
            if (delta_row[m] > d_max) d_max = delta_row[m];
        }
    }

    // Phase 3: Normalize and store into cnn_input[channel][index]
    for (int t = 0; t < num_frames; t++) {
        float32_t mel_row2[N_MELS];
        float32_t delta_row2[N_MELS];

        // Rebuild mel row
        for (int m = 0; m < N_MELS; m++)
            mel_row2[m] = mel_history[m][t];

        compute_delta_frame(t, delta_row2);

        for (int m = 0; m < N_MELS; m++) {
            int idx = m * MEL_SPEC_WIDTH + t;
            cnn_input[0][idx] = norm255(mel_row2[m], global_min, global_max);
            cnn_input[1][idx] = norm255(delta_row2[m], d_min, d_max);
        }
    }
}

// ======================================================
// Load 2 channels into FIFO sequentially
// ======================================================
static void load_cnn_input(void)
{
    volatile uint32_t *fifo = (uint32_t*)0x50000008;
    volatile uint32_t *stat = (uint32_t*)0x50000004;

    for (int ch = 0; ch < CHANNELS; ch++) {
        for (int i = 0; i < N_MELS * MEL_SPEC_WIDTH; i++) {
            while (*stat & 1); // wait
            *fifo = cnn_input[ch][i];
        }
    }
}

// ======================================================
int main(void)
{
    MXC_ICC_Enable(MXC_ICC0);
    MXC_SYS_Clock_Select(MXC_SYS_CLOCK_IPO);
    SystemCoreClockUpdate();

    printf("\n=== MAX78000 — 2-Channel Mel+Delta Version-A ===\n");

    arm_rfft_fast_init_f32(&fft_instance, N_FFT);
    init_hann();

    // CNN setup
    cnn_disable();
    cnn_init();
    cnn_load_weights();
    cnn_load_bias();
    cnn_configure();


    extern void CNN_IRQHandler(void);
    // MXC_NVIC_SetVector(CNN_IRQn, CNN_ISR);
    NVIC_EnableIRQ(CNN_IRQn);

    int correct = 0;

    for (int i = 0; i < NUM_TEST_SAMPLES; i++) {
        printf("\n=== SAMPLE %d/%d ===\n", i+1, NUM_TEST_SAMPLES);

        preprocess_audio(TEST_SAMPLES[i], SAMPLE_SIZE);

        cnn_time = 0;
        cnn_start();
        load_cnn_input();

        while (!cnn_time);

        int32_t ml[CNN_NUM_OUTPUTS];
        q15_t soft[CNN_NUM_OUTPUTS];

        cnn_unload((uint32_t*)ml);
        softmax_q17p14_q15((q31_t*)ml, CNN_NUM_OUTPUTS, soft);

        int pred = (soft[1] > soft[0]) ? 1 : 0;
        printf("Prediction: %s\n", pred ? "COUGH" : "NO-COUGH");

        if (pred == TRUE_LABELS[i]) correct++;
    }

    printf("\nFINAL ACCURACY: %d/%d\n", correct, NUM_TEST_SAMPLES);

    while (1);
}
