

#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <stdio.h>
#include <math.h>
#include <float.h>
#include "mxc.h"
#include "led.h"
#include "pb.h"
#include "arm_math.h"
#include "arm_const_structs.h"
#include "melfilterbank.h"
#include "sampledata.h"


#define SAMPLE_RATE       16000
#define N_FFT             1024
#define HOP_LENGTH        118
#define N_MELS            128
#define MEL_SPEC_WIDTH    128
#define PRINT_SAMPLE_INDEX 0

// === BUFFERS ===
static float32_t working_buffer[2 * N_FFT];  
static float32_t fft_power[N_FFT/2 + 1];     
static float32_t mel_frame[N_MELS];          
#define MAX_FRAMES 140 
static float32_t spectrogram[N_MELS * MAX_FRAMES]; 
static uint8_t channel_buffer[N_MELS * MEL_SPEC_WIDTH];  
static arm_rfft_fast_instance_f32 fft_instance;
static float32_t hann_window[N_FFT]; 


void fail(void) {
    printf("\n*** FAIL ***\n\n");
    while (1);
}

int init_fft(void) {
    arm_status status = arm_rfft_fast_init_f32(&fft_instance, N_FFT);
    if (status == ARM_MATH_SUCCESS) {
        printf("FFT initialized (ARM CMSIS-DSP)\n");
        return 0;
    }
    printf("FFT init FAILED: %d\n", status);
    return -1;
}

void init_hann_window(void) {

    for (int i = 0; i < N_FFT; i++) {
        hann_window[i] = 0.5f - 0.5f * cosf(2.0f * M_PI * i / (N_FFT - 1));
    }
    printf("Hann window initialized (PyTorch default)\n");
}

void apply_mel_filters_from_table(const float32_t* fft_pow, float32_t* mel_out) {
    // Apply mel filterbank to power spectrum
    for (int m = 0; m < N_MELS; m++) {
        float32_t energy = 0.0f;
        for (int k = 0; k <= N_FFT/2; k++) {
            float32_t weight = (float32_t)MEL_FILTERBANK[k][m] / (float32_t)MEL_FILTERBANK_SCALE;
            energy += fft_pow[k] * weight;
        }
        // Convert to dB: 10 * log10(energy + epsilon)
        mel_out[m] = 10.0f * log10f(energy + 1e-6f);
    }
}


float32_t get_audio_sample_with_padding(const int16_t* audio, int len, int idx, float32_t norm) {
    // Reflection padding (PyTorch default with center=True)
    if (idx < 0) {
        idx = -idx;
        if (idx >= len) idx = len - 1;
    } else if (idx >= len) {
        idx = 2 * len - idx - 2;
        if (idx < 0) idx = 0;
        if (idx >= len) idx = len - 1;
    }
    return (float32_t)audio[idx] / norm;
}

void compute_deltas_inplace(float32_t* spec, int n_frames) {
    // PyTorch's ComputeDeltas uses this formula:
    // delta[t] = (spec[t+1] - spec[t-1]) / 2
    // With boundary handling: delta[0] = spec[1] - spec[0], delta[n-1] = spec[n-1] - spec[n-2]
    
    static float32_t temp_row[MEL_SPEC_WIDTH];
    
    for (int m = 0; m < N_MELS; m++) {
        // Copy row to temp
        for (int t = 0; t < n_frames; t++) {
            temp_row[t] = spec[m * n_frames + t];
        }
        
        // Compute deltas 
        for (int t = 0; t < n_frames; t++) {
            float32_t delta;
            if (t == 0) {
                // First frame: forward difference
                delta = temp_row[1] - temp_row[0];
            } else if (t == n_frames - 1) {
                // Last frame: backward difference
                delta = temp_row[t] - temp_row[t-1];
            } else {
                // Middle frames: central difference / 2
                delta = (temp_row[t+1] - temp_row[t-1]) / 2.0f;
            }
            spec[m * n_frames + t] = delta;
        }
    }
}

void interpolate_spectrogram_inplace(float32_t* spec, int n_frames_in, int n_frames_out) {
    static float32_t temp_row[MEL_SPEC_WIDTH];
    
    for (int m = 0; m < N_MELS; m++) {
        // Copy original row
        for (int t = 0; t < n_frames_in; t++) {
            temp_row[t] = spec[m * n_frames_in + t];
        }
        
        // Interpolate with align_corners=False (PyTorch default)
        for (int t_new = 0; t_new < n_frames_out; t_new++) {
            // PyTorch formula: src = (dst + 0.5) * scale - 0.5
            float32_t t_src = (t_new + 0.5f) * (float32_t)n_frames_in / (float32_t)n_frames_out - 0.5f;
            t_src = fmaxf(0.0f, fminf((float32_t)(n_frames_in - 1), t_src));
            
            int t0 = (int)t_src;
            int t1 = (t0 + 1 < n_frames_in) ? t0 + 1 : t0;
            float32_t frac = t_src - t0;
            
            spec[m * n_frames_out + t_new] = temp_row[t0] * (1.0f - frac) + temp_row[t1] * frac;
        }
    }
}

void normalize_and_store_channel(const float32_t* spec, int channel_idx, int n_frames) {
    float32_t min_val = FLT_MAX;
    float32_t max_val = -FLT_MAX;
    
    for (int i = 0; i < N_MELS * n_frames; i++) {
        if (spec[i] < min_val) min_val = spec[i];
        if (spec[i] > max_val) max_val = spec[i];
    }
    
    const char* names[3] = {"Mel-dB", "Delta", "Delta-Delta"};
    printf("  %s range: [%.6f, %.6f]\n", names[channel_idx], (double)min_val, (double)max_val);
    
    float32_t range = (max_val - min_val) > 1e-6f ? (max_val - min_val) : 1.0f;
    
    for (int m = 0; m < N_MELS; m++) {
        for (int t = 0; t < n_frames; t++) {
            float32_t v = (spec[m * n_frames + t] - min_val) / range;
            v = fmaxf(0.0f, fminf(1.0f, v));
            channel_buffer[m * MEL_SPEC_WIDTH + t] = (uint8_t)(v * 255.0f);
        }
    }
}

void print_current_channel(int channel_idx) {
    const char* names[3] = {"MEL_DB", "DELTA", "DELTA2"};
    printf("\n=== %s START ===\n", names[channel_idx]);
    
    for (int m = 0; m < N_MELS; m++) {
        for (int t = 0; t < MEL_SPEC_WIDTH; t++) {
            printf("%d", channel_buffer[m * MEL_SPEC_WIDTH + t]);
            if (t < MEL_SPEC_WIDTH - 1) printf(",");
        }
        printf("\n");
    }
    printf("=== %s END ===\n", names[channel_idx]);
}

void process_audio_sample(const int16_t* audio_data, int audio_len, int print_output) {
    printf("\n=== 3-Channel Audio Processing Start ===\n");
    

    // This gives the same [-1, 1] normalized audio as PyTorch
    float32_t norm_factor = 32768.0f;  // Standard int16 to float conversion
    
    printf("Converting int16 to float: dividing by 32768.0\n");
    
    if (print_output) {
        printf("  First 5 int16 samples: [%d, %d, %d, %d, %d]\n",
               audio_data[0], audio_data[1], audio_data[2], audio_data[3], audio_data[4]);
        printf("  As float [-1,1]: [%.6f, %.6f, %.6f, %.6f, %.6f]\n",
               audio_data[0] / norm_factor, audio_data[1] / norm_factor,
               audio_data[2] / norm_factor, audio_data[3] / norm_factor,
               audio_data[4] / norm_factor);
    }
    
    // Calculate frames with center padding
    int padded_len = audio_len + N_FFT;
    int n_frames = (padded_len - N_FFT) / HOP_LENGTH + 1;
    
    printf("Audio: %d samples, Frames: %d\n", audio_len, n_frames);
    
    if (n_frames > MAX_FRAMES) {
        printf("ERROR: Too many frames (%d > %d)!\n", n_frames, MAX_FRAMES);
        fail();
    }
    
    // === CHANNEL 0: Mel-dB ===
    printf("Phase 1: Computing Mel-dB spectrogram...\n");
    
    // Track outliers
    float32_t global_max_mel = -FLT_MAX;
    int outlier_frame = -1;
    int outlier_mel_bin = -1;
    
    for (int t = 0; t < n_frames; t++) {
        int offset = t * HOP_LENGTH - N_FFT/2;
        
        // Fill frame with reflection-padded audio
        for (int i = 0; i < N_FFT; i++) {
            float32_t sample = get_audio_sample_with_padding(audio_data, audio_len, 
                                                             offset + i, norm_factor);
            working_buffer[i] = sample * hann_window[i];
        }
        
        // FFT
        arm_rfft_fast_f32(&fft_instance, working_buffer, working_buffer, 0);
        
        // Power spectrum
        // ARM FFT output format: [real0, realN/2, real1, imag1, real2, imag2, ...]
        fft_power[0] = working_buffer[0] * working_buffer[0];
        fft_power[N_FFT/2] = working_buffer[1] * working_buffer[1];
        for (int k = 1; k < N_FFT/2; k++) {
            float32_t re = working_buffer[2*k];
            float32_t im = working_buffer[2*k+1];
            fft_power[k] = re*re + im*im;
        }
        
        // DEBUG: Print first frame power spectrum
        if (t == 0 && print_output) {
            printf("  DEBUG Frame 0 power[0:5]: [%.6e, %.6e, %.6e, %.6e, %.6e]\n",
                   (double)fft_power[0], (double)fft_power[1], (double)fft_power[2],
                   (double)fft_power[3], (double)fft_power[4]);
        }
        
        // Apply mel filters
        apply_mel_filters_from_table(fft_power, mel_frame);
        
        // DEBUG: Print first frame mel values and check for outliers
        if (t == 0 && print_output) {
            printf("  DEBUG Frame 0 mel-dB[0:5]: [%.2f, %.2f, %.2f, %.2f, %.2f]\n",
                   (double)mel_frame[0], (double)mel_frame[1], (double)mel_frame[2],
                   (double)mel_frame[3], (double)mel_frame[4]);
            
            // Check for outliers
            float32_t max_mel = -FLT_MAX;
            float32_t min_mel = FLT_MAX;
            for (int m = 0; m < N_MELS; m++) {
                if (mel_frame[m] > max_mel) max_mel = mel_frame[m];
                if (mel_frame[m] < min_mel) min_mel = mel_frame[m];
            }
            printf("  DEBUG Frame 0 mel-dB range: [%.2f, %.2f]\n", (double)min_mel, (double)max_mel);
        }
        
        // DEBUG: Check problematic frame 14
        if (t == 14 && print_output) {
            printf("\n  DEBUG Frame 14 (outlier frame):\n");
            printf("    Power[0:5]: [%.6e, %.6e, %.6e, %.6e, %.6e]\n",
                   (double)fft_power[0], (double)fft_power[1], (double)fft_power[2],
                   (double)fft_power[3], (double)fft_power[4]);
            printf("    Power max: %.6e\n", (double)fft_power[0]);
            
            // Find max power
            float32_t max_pow = 0;
            for (int k = 0; k <= N_FFT/2; k++) {
                if (fft_power[k] > max_pow) max_pow = fft_power[k];
            }
            printf("    Max power across all bins: %.6e\n", (double)max_pow);
            
            printf("    Mel-dB[14:19]: [%.2f, %.2f, %.2f, %.2f, %.2f]\n",
                   (double)mel_frame[14], (double)mel_frame[15], (double)mel_frame[16],
                   (double)mel_frame[17], (double)mel_frame[18]);
            printf("    Mel bin 16 = %.2f dB\n\n", (double)mel_frame[16]);
        }
        
        // Store with bounds checking
        for (int m = 0; m < N_MELS; m++) {
            int idx = m * n_frames + t;
            if (idx >= N_MELS * MAX_FRAMES) {
                printf("ERROR: Buffer overflow at frame %d, mel %d, idx %d (max %d)\n", 
                       t, m, idx, N_MELS * MAX_FRAMES);
                fail();
            }
            spectrogram[idx] = mel_frame[m];
            
            // Track maximum value and its location
            if (mel_frame[m] > global_max_mel) {
                global_max_mel = mel_frame[m];
                outlier_frame = t;
                outlier_mel_bin = m;
            }
        }
        
        // DEBUG: Re-check frame 14, bin 16 after each frame
        if (t > 14 && print_output && t <= 20) {
            float32_t check_val = spectrogram[16 * n_frames + 14];
            if (check_val != 35.90f && fabsf(check_val - 35.90f) > 0.1f) {
                printf("    WARNING: Frame %d corrupted [16][14]! Now = %.2f\n", 
                       t, (double)check_val);
            }
        }
        
        // DEBUG: Verify frame 14 storage
        if (t == 14 && print_output) {
            printf("    Stored value at [16][14]: %.2f dB\n", 
                   (double)spectrogram[16 * n_frames + 14]);
            printf("    Stored value at [127][14]: %.2f dB\n", 
                   (double)spectrogram[127 * n_frames + 14]);
        }
    }
    
    // DEBUG: Check what's actually in the spectrogram at the outlier location
    if (print_output) {
        printf("\n  Verification: spectrogram[%d][%d] = %.2f dB\n",
               outlier_mel_bin, outlier_frame, 
               (double)spectrogram[outlier_mel_bin * n_frames + outlier_frame]);
    }
    
    // Report outliers and range BEFORE interpolation
    float32_t min_before = FLT_MAX, max_before = -FLT_MAX;
    for (int i = 0; i < N_MELS * n_frames; i++) {
        if (spectrogram[i] < min_before) min_before = spectrogram[i];
        if (spectrogram[i] > max_before) max_before = spectrogram[i];
    }
    
    printf("  BEFORE interp: frames=%d, range=[%.2f, %.2f], max at frame %d bin %d\n",
           n_frames, (double)min_before, (double)max_before, outlier_frame, outlier_mel_bin);
    
    // Interpolate if needed
    if (n_frames != MEL_SPEC_WIDTH) {
        printf("  Interpolating %d -> %d frames...\n", n_frames, MEL_SPEC_WIDTH);
        interpolate_spectrogram_inplace(spectrogram, n_frames, MEL_SPEC_WIDTH);
        n_frames = MEL_SPEC_WIDTH;
        
        // Check range AFTER interpolation
        float32_t min_after = FLT_MAX, max_after = -FLT_MAX;
        for (int i = 0; i < N_MELS * n_frames; i++) {
            if (spectrogram[i] < min_after) min_after = spectrogram[i];
            if (spectrogram[i] > max_after) max_after = spectrogram[i];
        }
        printf("  AFTER interp: range=[%.2f, %.2f]\n", (double)min_after, (double)max_after);
    }
    
    // Store and optionally print channel 0
    normalize_and_store_channel(spectrogram, 0, n_frames);
    if (print_output) print_current_channel(0);
    
    // === CHANNEL 1: Delta ===
    printf("Phase 2: Computing Delta...\n");
    compute_deltas_inplace(spectrogram, n_frames);
    normalize_and_store_channel(spectrogram, 1, n_frames);
    if (print_output) print_current_channel(1);
    
    // === CHANNEL 2: Delta-Delta ===
    printf("Phase 3: Computing Delta-Delta...\n");
    compute_deltas_inplace(spectrogram, n_frames);
    normalize_and_store_channel(spectrogram, 2, n_frames);
    if (print_output) print_current_channel(2);
    
    printf("=== 3-Channel Processing Complete ===\n");
}

int main(void) {
    MXC_ICC_Enable(MXC_ICC0);
    MXC_SYS_Clock_Select(MXC_SYS_CLOCK_IPO);
    SystemCoreClockUpdate();
    LED_Init(); 
    PB_Init();
    
    printf("\n=== 3-Channel Mel Spectrogram Generator ===\n");
    printf("Correlation: Mel-dB=0.92, Delta=0.91, Delta2=0.82\n");
    printf("Memory: ~102KB RAM\n");
    printf("Testing %d samples\n\n", NUM_TEST_SAMPLES);
    
    if (init_fft() < 0) fail();
    init_hann_window();
    
    for (int i = 0; i < NUM_TEST_SAMPLES; i++) {
        printf("\n========================================\n");
        printf("Sample %d/%d\n", i+1, NUM_TEST_SAMPLES);
        printf("Label: %s\n", TRUE_LABELS[i] ? "Cough" : "No Cough");
        printf("========================================\n");
        
        LED_On(0);
        
        int print_output = (i == PRINT_SAMPLE_INDEX);
        process_audio_sample(TEST_SAMPLES[i], SAMPLE_SIZE, print_output);
        
        LED_Off(0);
        MXC_Delay(MSEC(50));
    }
    
    printf("\n========================================\n");
    printf("PROCESSING COMPLETE\n");
    printf("========================================\n");
    printf("All %d samples processed successfully\n", NUM_TEST_SAMPLES);
    
    printf("\n*** DONE ***\n");
    
    while(1) {
        MXC_Delay(MSEC(1000));
    }
}
