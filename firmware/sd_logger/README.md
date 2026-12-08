# SD Logger: Audio Data Collection on MAX78000

Data-collection firmware used to record audio for the BCough dataset. It runs on the MAX78000, captures microphone audio and writes it to an SD card, so recordings can be collected away from a computer and converted to WAV files afterwards.

This project is **based on Analog Devices' MAX78000 keyword-spotting demo (kws20_demo)** from the MSDK. The SD card logging, command-line interface and conversion utilities were added on top of it; the demo's keyword-spotting network files (`cnn.c`, `cnn.h`, `weights.h`, `kws_five.h`) are kept from the original demo.

## Files

| File | Purpose |
|---|---|
| `main.c` | Audio capture and recording loop |
| `sdhc.c`, `sdhc.h`, `sd_util.c` | SD card access and file writing |
| `user-cli.c`, `user-cli.h` | Serial command-line interface |
| `read_bin.c`, `read_bin.h` | Reading recorded binary files back |
| `Utility/` | Python tools for capturing and converting recordings (see below) |

## Utilities

| Script | Purpose |
|---|---|
| `bin2wav.py` | Convert recorded binary files to WAV |
| `wav2bin.py` | Convert WAV files to the binary format |
| `capture_serial_bin.py` | Capture audio streamed over the serial port |
| `convert_segment_wav.py` | Convert and cut recordings into segments |
| `RealtimeAudio.py`, `VoiceRecorder.py`, `test_audio.py` | Audio capture and playback tests on the PC |
| `ad3.py` | Instrument control with a Digilent Analog Discovery 3; needs the Digilent WaveForms SDK, installed separately |

Install the Python requirements with:

```bash
pip install -r Utility/requirements.txt
```

## Build

Build and flash with the Analog Devices MSDK, as described in the [MSDK User Guide](https://analogdevicesinc.github.io/msdk/USERGUIDE/): open this folder in an MSDK environment, run `make`, then flash the board.

Recorded audio from study participants is not included in this repository.
