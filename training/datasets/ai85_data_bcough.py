#!/usr/bin/env python3
"""
2-Class Cough / Non-Cough Dataset Loader for MAX78000
Compatible with LOSO fold folders and AI85CoughNet 1ch / 2ch / 3ch models.

Channel meaning:
  - 1-ch: Mel
  - 2-ch: Mel + Delta
  - 3-ch: Mel + Delta + Delta-Delta

Sensor modes:
  - "ac": use training/<class>/ac/*.wav and testing/<class>/ac/*.wav
  - "bc": use training/<class>/bc/*.wav and testing/<class>/bc/*.wav

SpecAugment:
  - aug_mode="none"       -> no masking
  - aug_mode="standard"   -> random freq/time masking
  - aug_mode="selective"  -> BC-safe masking: protect high-frequency resonance band
"""

import random
from pathlib import Path

import torch
from torch.utils.data import Dataset
import torchaudio
import torchaudio.transforms as T
import ai8x


class Cough2ClassFoldDataset(Dataset):
    """2-class cough dataset with Mel / Delta / Delta-Delta channel options."""
    class_names = ['cough', 'non_cough']
    class_to_idx = {'cough': 0, 'non_cough': 1}

    def __init__(self,
                 fold_root,
                 split='training',
                 sensor_mode='ac',          # "ac" | "bc"
                 feature_channels=1,        # 1 | 2 | 3  -> Mel / Mel+Δ / Mel+Δ+Δ²
                 transform=None,
                 sample_rate=16000,
                 bits=16,
                 feature_type='mel',
                 n_mels=128,
                 n_mfcc=128,
                 n_fft=1024,
                 hop_length=118,
                 win_length=None,
                 segment_duration=1.0,    #1.0, 0.75, 0.5
                 balance_classes=False,
                 max_samples=None,
                 return_path=True,

                 # -------- SpecAugment controls --------
                 aug_mode='none',           # "none" | "standard" | "selective"
                 apply_aug=True,            # only used during training
                 num_aug_masks=(1, 2),      # randomly choose 1..2 mask rounds
                 freq_mask_width=(1, 8),    # e.g. (1,2), (1,4), (1,8)
                 time_mask_width=(1, 8),    # e.g. (1,2), (1,4), (1,8)

                 # selective / BC-safe protection band
                 protect_fmin=96,
                 protect_fmax=128):
        super().__init__()

        self.fold_root = Path(fold_root)
        self.split = split
        self.sensor_mode = sensor_mode.lower()
        self.feature_channels = int(feature_channels)
        self.transform = transform

        self.sample_rate = sample_rate
        self.bits = bits
        self.feature_type = str(feature_type).lower()
        self.n_mels = n_mels
        self.n_mfcc = n_mfcc
        self.n_fft = n_fft
        self.hop_length = hop_length
        self.win_length = win_length or n_fft
        self.segment_duration = segment_duration
        self.balance_classes = balance_classes
        self.max_samples = max_samples
        self.return_path = return_path

        self.aug_mode = str(aug_mode).lower().strip()
        self.apply_aug = bool(apply_aug)
        self.num_aug_masks = num_aug_masks
        self.freq_mask_width = freq_mask_width
        self.time_mask_width = time_mask_width
        self.protect_fmin = int(protect_fmin)
        self.protect_fmax = int(protect_fmax)

        assert self.split in ('training', 'testing')
        assert self.sensor_mode in ('ac', 'bc')
        assert self.feature_channels in (1, 2, 3)
        assert self.aug_mode in ('none', 'standard', 'selective')
        assert self.feature_type in ('mel', 'mfcc')

        self._mel = T.MelSpectrogram(
            sample_rate=self.sample_rate,
            n_fft=self.n_fft,
            hop_length=self.hop_length,
            win_length=self.win_length,
            n_mels=self.n_mels
        )

        self._mfcc = T.MFCC(
        sample_rate=self.sample_rate,
        n_mfcc=self.n_mfcc,
        melkwargs={
            'n_fft': self.n_fft,
            'hop_length': self.hop_length,
            'win_length': self.win_length,
            'n_mels': self.n_mels,
        }
        )


        self._delta = T.ComputeDeltas()

        self.items = self._gather_audio_files()

    # -------------------------------------------------------
    # File gathering
    # -------------------------------------------------------
    def _gather_audio_files(self):
        split_dir = self.fold_root / self.split
        if not split_dir.exists():
            raise FileNotFoundError(f"Split folder not found: {split_dir}")

        cough_files = []
        non_cough_files = []

        for cls in self.class_names:
            y = self.class_to_idx[cls]
            wav_dir = split_dir / cls / self.sensor_mode
            if not wav_dir.exists():
                continue

            files = sorted(wav_dir.glob("*.wav"))
            pairs = [(str(p), y) for p in files]

            if cls == 'cough':
                cough_files.extend(pairs)
            else:
                non_cough_files.extend(pairs)

        print(f"[{self.fold_root.name} | {self.split} | {self.sensor_mode} | {self.feature_channels}ch] "
              f"cough={len(cough_files)}, non_cough={len(non_cough_files)}, "
              f"total={len(cough_files) + len(non_cough_files)}")

        if self.balance_classes and min(len(cough_files), len(non_cough_files)) > 0:
            n_min = min(len(cough_files), len(non_cough_files))
            cough_files = random.sample(cough_files, n_min)
            non_cough_files = random.sample(non_cough_files, n_min)
            print(f"[{self.fold_root.name} | {self.split}] balanced to {n_min} per class")

        all_files = cough_files + non_cough_files
        random.shuffle(all_files)

        if self.max_samples is not None and len(all_files) > self.max_samples:
            all_files = all_files[:self.max_samples]

        return all_files

    def __len__(self):
        return len(self.items)

    # -------------------------------------------------------
    # Main item
    # -------------------------------------------------------
    def __getitem__(self, idx):
        path, label = self.items[idx]

        waveform = self._load_wav(path)
        mel = self._extract_logmel_128x128(waveform)   # (1,128,128)

        if self.feature_channels == 1:
            features = mel

        elif self.feature_channels == 2:
            mel_delta = self._delta(mel)
            features = torch.cat([mel, mel_delta], dim=0)   # (2,128,128)

        else:  # 3 channels
            mel_delta = self._delta(mel)
            mel_delta2 = self._delta(mel_delta)
            features = torch.cat([mel, mel_delta, mel_delta2], dim=0)   # (3,128,128)

        # Apply SpecAugment only during training
        if self.split == 'training' and self.apply_aug and self.aug_mode != 'none':
            features = self._apply_specaugment(features)

        if self.transform:
            features = self.transform(features)

        y = torch.tensor(label, dtype=torch.long)

        if self.return_path:
            return features, y, path
        return features, y

    # -------------------------------------------------------
    # Audio loading
    # -------------------------------------------------------
    def _load_wav(self, path):
        waveform, sr = torchaudio.load(path)

        # stereo -> mono
        if waveform.shape[0] > 1:
            waveform = torch.mean(waveform, dim=0, keepdim=True)

        # resample
        if sr != self.sample_rate:
            resampler = T.Resample(orig_freq=sr, new_freq=self.sample_rate)
            waveform = resampler(waveform)

        # normalize amplitude
        waveform = waveform / (waveform.abs().max() + 1e-9)

        # trim/pad to fixed duration
        target_len = int(self.sample_rate * self.segment_duration)
        cur_len = waveform.shape[1]

        if cur_len > target_len:
            start = (cur_len - target_len) // 2
            waveform = waveform[:, start:start + target_len]
        elif cur_len < target_len:
            pad_left = (target_len - cur_len) // 2
            pad_right = target_len - cur_len - pad_left
            waveform = torch.nn.functional.pad(waveform, (pad_left, pad_right))

        waveform = self._quantize_audio(waveform)
        return waveform

    def _quantize_audio(self, waveform):
        """Simulate 8-bit or 16-bit quantization."""
        if self.bits == 8:
            waveform = ((waveform + 1) * 127.5).clamp(0, 255)
            waveform = waveform.byte().float() / 255.0
        elif self.bits == 16:
            waveform = ((waveform + 1) * 32767.5).clamp(0, 65535)
            waveform = waveform.short().float() / 32768.0
        return waveform

    # -------------------------------------------------------
    # Feature extraction
    # -------------------------------------------------------
    # def _extract_logmel_128x128(self, waveform):
    #     feat = self._mel(waveform)                     # (1, n_mels, time)
    #     feat = torch.log(feat + 1e-9)                 # log-mel
    #     feat = torch.nn.functional.interpolate(
    #         feat.unsqueeze(0), size=(128, 128)
    #     ).squeeze(0)                                  # (1,128,128)
    #     return feat

    def _extract_logmel_128x128(self, waveform):
        if self.feature_type == 'mel':
            feat = self._mel(waveform)
            feat = torch.log(feat + 1e-9)
        elif self.feature_type == 'mfcc':
            feat = self._mfcc(waveform)
        else:
            raise ValueError("feature_type must be 'mel' or 'mfcc'")

        feat = torch.nn.functional.interpolate(
            feat.unsqueeze(0), size=(128, 128)
        ).squeeze(0)
        return feat

    # -------------------------------------------------------
    # SpecAugment
    # -------------------------------------------------------
    def _rand_width(self, width_cfg):
        lo, hi = int(width_cfg[0]), int(width_cfg[1])
        if hi < lo:
            lo, hi = hi, lo
        return random.randint(lo, hi)

    def _apply_freq_mask_standard(self, features, f_width):
        _, F, _ = features.shape
        if f_width <= 0 or f_width > F:
            return features

        max_f0 = F - f_width
        if max_f0 < 0:
            return features

        f0 = random.randint(0, max_f0)
        features[:, f0:f0 + f_width, :] = 0.0
        return features

    def _apply_freq_mask_selective(self, features, f_width):
        """
        BC-safe frequency masking:
        do not mask the protected high-frequency band [protect_fmin, protect_fmax).
        """
        _, F, _ = features.shape
        if f_width <= 0 or f_width > F:
            return features

        valid_starts = []
        for f0 in range(0, F - f_width + 1):
            f1 = f0 + f_width
            overlaps_protected = not (f1 <= self.protect_fmin or f0 >= self.protect_fmax)
            if not overlaps_protected:
                valid_starts.append(f0)

        if not valid_starts:
            return features

        f0 = random.choice(valid_starts)
        features[:, f0:f0 + f_width, :] = 0.0
        return features

    def _apply_time_mask(self, features, t_width):
        _, _, Tdim = features.shape
        if t_width <= 0 or t_width > Tdim:
            return features

        max_t0 = Tdim - t_width
        if max_t0 < 0:
            return features

        t0 = random.randint(0, max_t0)
        features[:, :, t0:t0 + t_width] = 0.0
        return features

    def _apply_specaugment(self, features):
        """
        Apply standard or selective SpecAugment.

        widths:
          freq_mask_width=(1,2), (1,4), (1,8), etc.
          time_mask_width=(1,2), (1,4), (1,8), etc.
        """
        features = features.clone()

        n_masks = random.randint(int(self.num_aug_masks[0]), int(self.num_aug_masks[1]))

        for _ in range(n_masks):
            # frequency mask
            f_width = self._rand_width(self.freq_mask_width)
            if f_width > 0:
                if self.aug_mode == 'standard':
                    features = self._apply_freq_mask_standard(features, f_width)
                elif self.aug_mode == 'selective':
                    features = self._apply_freq_mask_selective(features, f_width)

            # time mask
            t_width = self._rand_width(self.time_mask_width)
            if t_width > 0:
                features = self._apply_time_mask(features, t_width)

        return features


# -------------------------------------------------------
# Wrapper for ai8x-training
# -------------------------------------------------------
def get_cough_2class_fold_dataset(data,
                                  load_train=True,
                                  load_test=True,
                                  sensor_mode='ac',
                                  feature_channels=1,
                                  sample_rate=16000,
                                  bits=16,
                                  feature_type='mel',
                                  n_mels=128,
                                  n_mfcc=128,
                                  n_fft=1024,
                                  hop_length=118,
                                  win_length=None,
                                  segment_duration=1.0,    #1.0, 0.75, 0.5
                                  balance_classes=False,
                                  max_samples=None,
                                  return_path=True,
                                  aug_mode='none',
                                  apply_aug=True,
                                  num_aug_masks=(1, 2),
                                  freq_mask_width=(1, 8),
                                  time_mask_width=(1, 8),
                                  protect_fmin=96,
                                  protect_fmax=128):
    (data_dir, args) = data

    transform = None
    if hasattr(args, 'normalize') and args.normalize:
        transform = ai8x.normalize(args=args)

    train_dataset, test_dataset = None, None

    common_kwargs = dict(
        fold_root=data_dir,
        sensor_mode=sensor_mode,
        feature_channels=feature_channels,
        transform=transform,
        sample_rate=sample_rate,
        bits=bits,
        n_mels=n_mels,
        n_fft=n_fft,
        hop_length=hop_length,
        win_length=win_length,
        segment_duration=segment_duration,
        balance_classes=balance_classes,
        max_samples=max_samples,
        return_path=return_path,
        aug_mode=aug_mode,
        apply_aug=apply_aug,
        num_aug_masks=num_aug_masks,
        freq_mask_width=freq_mask_width,
        time_mask_width=time_mask_width,
        protect_fmin=protect_fmin,
        protect_fmax=protect_fmax,
    )

    if load_train:
        train_dataset = Cough2ClassFoldDataset(split='training', **common_kwargs)
        print("✅ Training dataset ready")

    if load_test:
        # turn off augmentation for testing automatically
        test_kwargs = dict(common_kwargs)
        test_kwargs['apply_aug'] = False
        test_dataset = Cough2ClassFoldDataset(split='testing', **test_kwargs)
        print("✅ Test dataset ready")

    return train_dataset, test_dataset


# -------------------------------------------------------
# Register for ai8x-training
# -------------------------------------------------------
datasets = [
    # ---------------- AC: no augmentation ----------------
    {
        'name': 'cough_2class_ac_1ch',
        'input': (1, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [3.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='ac', feature_channels=1, aug_mode='none', **kw
        ),
    },
    {
        'name': 'cough_2class_ac_2ch',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='ac', feature_channels=2, aug_mode='none', **kw
        ),
    },
    {
        'name': 'cough_2class_ac_3ch',
        'input': (3, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='ac', feature_channels=3, aug_mode='none', **kw
        ),
    },

    # ---------------- BC: no augmentation ----------------
    {
        'name': 'cough_2class_bc_1ch',
        'input': (1, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [3.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='bc', feature_channels=1, aug_mode='selective', **kw
        ),
    },
    {
        'name': 'cough_2class_bc_2ch',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='bc', feature_channels=2, aug_mode='none', **kw
        ),
    },
    {
        'name': 'cough_2class_bc_3ch',
        'input': (3, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='bc', feature_channels=3, aug_mode='none', **kw
        ),
    },

    # ---------------- AC baseline aliases (2-ch = Mel + Δ) ----------------
    {
        'name': 'cough_2class_ac',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='ac', feature_channels=2, aug_mode='none', **kw
        ),
    },
    {
        'name': 'cough_2class_bc',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data, sensor_mode='bc', feature_channels=2, aug_mode='none', **kw
        ),
    },

    # ---------------- Standard SpecAugment examples ----------------
    {
        'name': 'cough_2class_ac_2ch_specaug_12',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data,
            sensor_mode='ac',
            feature_channels=2,
            aug_mode='standard',
            freq_mask_width=(1, 2),
            time_mask_width=(1, 2),
            **kw
        ),
    },
    {
        'name': 'cough_2class_bc_2ch_specaug_12',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data,
            sensor_mode='bc',
            feature_channels=2,
            aug_mode='standard',
            freq_mask_width=(1, 2),
            time_mask_width=(1, 2),
            **kw
        ),
    },

    # ---------------- BC-safe selective SpecAugment examples ----------------
    {
        'name': 'cough_2class_bc_2ch_selaug_12',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data,
            sensor_mode='bc',
            feature_channels=2,
            aug_mode='selective',
            freq_mask_width=(1, 2),
            time_mask_width=(1, 2),
            protect_fmin=96,
            protect_fmax=128,
            **kw
        ),
    },
    {
        'name': 'cough_2class_bc_2ch_selaug_14',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data,
            sensor_mode='bc',
            feature_channels=2,
            aug_mode='selective',
            freq_mask_width=(1, 4),
            time_mask_width=(1, 4),
            protect_fmin=96,
            protect_fmax=128,
            **kw
        ),
    },
    {
        'name': 'cough_2class_bc_2ch_selaug_18',
        'input': (2, 128, 128),
        'output': ('cough', 'non_cough'),
        'weight': [2.0, 1.0],
        'loader': lambda data, **kw: get_cough_2class_fold_dataset(
            data,
            sensor_mode='bc',
            feature_channels=2,
            aug_mode='selective',
            freq_mask_width=(1, 8),
            time_mask_width=(1, 8),
            protect_fmin=96,
            protect_fmax=128,
            **kw
        ),
    },
]