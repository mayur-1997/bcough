import argparse
import wave
import pyaudio  
import numpy as np
import matplotlib.pyplot as plt
from pathlib import Path


CHUNK = 128  # number of data points to read at a time and average for threshold
RATE = 16384  # Sampling rate
WINDOW = 16384  # number of samples to collect and send to AI85
THRESHOLD = 130  # voice detection threshold
YLIM = 10000  # Max Y value in Plots
PREAMBLE = 20 * CHUNK  # how many samples before beginning of keyword


def main():
    binfile = Path("C:\\Users\\tiger\\Documents\\kws_sd\\seven1.bin")
    wavfile = Path("C:\\Users\\tiger\\Documents\\wav\\seven1.wav")

    with open(binfile, "rb") as bin:
        wavefile = wave.open(str(wavfile), 'rb')
        original = wavfile.read_bytes()
        generated = bin.read()

    assert original  == generated

    

if __name__ == "__main__":
    main()