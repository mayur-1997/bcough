# BCough: On-Device Cough Detection with a Bone-Conduction Wearable

Code, trained models and results for **BCough**, a chest-worn cough detector that runs entirely on the **MAX78000** microcontroller's CNN accelerator. A bone-conduction microphone picks up cough vibrations through the body, so detection works without recording room audio and without sending anything to the cloud.

> Paper: M. Sanap, J. de la Viesca, A. Shah, S. Dalal, E. Lobaton. *BCough: Design and Evaluation of a Bone-Conduction Embedded AI Platform for On-Device Cough Detection.* **MDPI Electronics**, 2026.

![BCough system overview](docs/bcough_overview.png)

## How it works

The figure shows the full BCough pipeline, from data collection to on-device inference.

**(a) Wearable sensing.** A custom chest-worn platform records two audio channels at the same time: a **bone-conduction (BC)** sensor in contact with the chest, which picks up vibrations travelling through the body, and a conventional **air-conduction (AC)** microphone. The two waveforms in the figure show the difference: the BC signal keeps the cough while staying much quieter to sounds in the room, so it is far less sensitive to background noise and to other people talking.

**(b) Everyday recording conditions.** Participants were recorded in four situations that mimic daily life: **sitting**, **walking**, **sitting while chatting** and **walking while chatting**. In each one they produced intermittent coughs along with common look-alike sounds and noise sources, such as sneezing, throat clearing, clothing rubbing and arm movement. A trained annotator labeled every segment as **cough** or **non-cough**.

**(c) Model development and evaluation.** For each leave-one-subject-out fold, the pipeline in [`training/`](training/) **trains** CoughNet on the remaining participants, **quantizes** it to 8-bit integers for the MAX78000, **evaluates** both the float and INT8 models on the held-out participant, and **summarizes** the results across folds and seeds into the tables in [`results/`](results/).

**(d) On-device deployment and inference.** The quantized tiny CNN is converted to C with ai8x-synthesis and runs on the **MAX78000's CNN accelerator**. The system is reported on detection quality (macro-F1, balanced accuracy, precision, recall, F1 and AUC), on **BC vs. AC** sensing, and on the embedded cost: **memory** (90 KB of 128 KB RAM) and **latency** (15–16 ms per inference).

---

## Results

5 participants, 19,955 labeled events, **leave-one-subject-out (LOSO)** evaluation: each fold holds out one participant entirely. Numbers are mean ± std across the 5 folds (4 seeds each).

| Metric | INT8 on MAX78000 (deployed) | Float |
|---|---|---|
| Macro-F1 | **0.80 ± 0.05** | 0.69 ± 0.07 |
| Balanced accuracy | **0.81 ± 0.05** | 0.71 ± 0.05 |
| Cough F1 | **0.74 ± 0.06** | 0.57 ± 0.05 |
| Cough recall | **0.79 ± 0.08** | 0.57 ± 0.03 |
| AUC | **0.89 ± 0.03** | 0.84 ± 0.12 |

| On-device (MAX78000, 50 MHz) | Value |
|---|---|
| Input | 1 s at 16 kHz → 128 × 128 log-mel spectrogram |
| Total RAM | 90 KB of 128 KB |
| CNN layer 0 memory | ~16.5 KB of 32 KB |
| Latency | 15–16 ms per inference |
| Energy | ~20 µJ per inference (measured with a Nordic power profiler) |

All metrics come from the CSV files in [`results/`](results/).

---

## Repository layout

```
training/            CoughNet model, LOSO dataset loader, full train → quantize → evaluate pipeline
synthesis/networks/  ai8x-synthesis network description (coughnet_1ch_128.yaml)
patches/             changes to Analog Devices' ai8x-training and ai8x-synthesis
UPSTREAM_COMMITS.txt exact ai8x-training / ai8x-synthesis commits the patches apply to
checkpoints/         20 INT8 checkpoints: 5 LOSO folds × 4 seeds
evaluation/          AUC computation from per-file predictions
results/             per-fold and per-seed metrics, float vs. INT8, AUC
docs/                system overview figure
firmware/
  realtime_freertos/   real-time detector: capture → features → CNN on FreeRTOS, with BLE
  cnn_inference/       on-board CNN check: known input → expected output
  feature_extraction/  on-device log-mel front end
  sd_logger/           data-collection firmware that records audio to an SD card
```

---

## Model

**CoughNet** is a 7-layer CNN (6 convolutions + 1 fully connected layer) sized for the MAX78000 accelerator. It takes a single-channel 128 × 128 log-mel spectrogram of 1 s of bone-conduction audio and outputs **cough** or **non-cough** (speech, sneeze, throat clear, rubbing, arm movement and other non-cough events are all non-cough). Training uses SpecAugment-style masking for augmentation; the network is then quantized to INT8 and converted to C with ai8x-synthesis.

---

## Reproducing training

This repo extends Analog Devices' official toolchain rather than copying it.

```bash
# 1. Get the toolchain at the commits used for the paper
git clone https://github.com/analogdevicesinc/ai8x-training.git
git clone https://github.com/analogdevicesinc/ai8x-synthesis.git
git -C ai8x-training  checkout 41459c4b9d55932b6cf03aabdb8b4c0e060d500f
git -C ai8x-synthesis checkout 6e7a7841a62ca117a6b732199fb77e7b35c7bc59

# 2. Apply the BCough changes
git -C ai8x-training  apply ../BCough/patches/ai8x-training.patch
git -C ai8x-synthesis apply ../BCough/patches/ai8x-synthesis.patch

# 3. Add the BCough model and dataset to ai8x-training
cp BCough/training/models/ai85_model_bcough.py   ai8x-training/models/
cp BCough/training/datasets/ai85_data_bcough.py  ai8x-training/datasets/
cp BCough/training/run_full_bcough_pipeline_with_summary.py ai8x-training/

# 4. Point to your data and run all LOSO folds
cd ai8x-training
export BCOUGH_DATA_ROOT=/path/to/LOSO_2CLASS_Bcough_v1
python run_full_bcough_pipeline_with_summary.py
```

Set the sensor and number of feature channels in the `RUNS` list at the top of the pipeline script: `("bc", 1)` is the bone-conduction, 1-channel model reported in the paper.

The patch to ai8x-training adds `--dump-preds`, `--dump-dir` and `--dump-tag`, which save a per-file prediction CSV during evaluation. `evaluation/compute_auc.py` computes AUC from those files:

```bash
python compute_auc.py --root logs/bcough/<run_folder> --tag q8
```

### Data

The recordings were collected from human participants under an IRB-approved protocol and are **not included**. The loader expects this layout:

```
LOSO_2CLASS_Bcough_v1/
└── fold_P1_OUT/            one folder per held-out participant (P1 … P5)
    ├── training/
    │   ├── cough/{bc,ac}/*.wav
    │   └── non_cough/{bc,ac}/*.wav
    └── testing/
        ├── cough/{bc,ac}/*.wav
        └── non_cough/{bc,ac}/*.wav
```

---

## Firmware

Built with the Analog Devices **MSDK** for the MAX78000.

| Project | What it does |
|---|---|
| `realtime_freertos/` | Real-time cough detection on FreeRTOS: audio capture, on-chip log-mel features and CNN inference, with BLE output, a serial command line and tickless idle for low power. Built on ADI's keyword-spotting (kws20) demo, with the CNN replaced by CoughNet and the application changed for cough detection. |
| `cnn_inference/` | Loads a stored test input, runs the CNN on the accelerator and checks the output against the expected result. Used to verify each synthesized model on the board. |
| `feature_extraction/` | Computes the 128 × 128 log-mel spectrogram on the Cortex-M4. |
| `sd_logger/` | Data-collection firmware that records audio to an SD card, plus Python utilities to convert recordings to WAV. |

To build one, open its folder in an MSDK environment and run `make`, then flash with the MSDK tools. See each folder's README for wiring and board details.

Files generated by ai8x-synthesis (`cnn.c`, `cnn.h`, `weights.h`, `softmax.c`) and code derived from ADI examples keep Analog Devices' original license headers.

---

## Citation

```bibtex
@article{sanap2026bcough,
  title   = {BCough: Design and Evaluation of a Bone-Conduction Embedded AI Platform for On-Device Cough Detection},
  author  = {Sanap, Mayur and de la Viesca, J. and Shah, A. and Dalal, S. and Lobaton, Edgar},
  journal = {Electronics},
  publisher = {MDPI},
  year    = {2026}
}
```

## Author

**Mayur Sanap**, Active Robotic Sensing Lab, NC State University · [GitHub](https://github.com/mayur-1997) · [LinkedIn](https://www.linkedin.com/in/mayur-sanap/) · [Google Scholar](https://scholar.google.com/citations?user=S5GfEiMAAAAJ)
