"""Optional CPU inference for the Basic Pitch 0.4.0 ONNX model."""
from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

MODEL_HASH = '2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec'


def model_path():
    if getattr(sys, 'frozen', False):
        return Path(__file__).resolve().parent / 'model' / 'nmp.onnx'
    spec = importlib.util.find_spec('basic_pitch')
    if spec and spec.origin:
        return Path(spec.origin).parent / 'saved_models' / 'icassp_2022' / 'nmp.onnx'
    return None


def available():
    path = model_path()
    return bool(path and path.is_file() and importlib.util.find_spec('onnxruntime'))


def infer(y, cancel, progress):
    import numpy as np
    import onnxruntime as ort

    from .transcribe import HOP, _check

    path = model_path()
    if not path or hashlib.sha256(path.read_bytes()).hexdigest() != MODEL_HASH:
        raise ValueError('缺少匹配的离线音高模型')
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    model = ort.InferenceSession(str(path), options, providers=['CPUExecutionProvider'])
    # Emit exactly 140 complete hops per window. Discard boundary context on
    # both sides so rounding the model window never accumulates timing drift.
    emit, context = 140, 16
    block = model.get_inputs()[0].shape[1]
    samples = np.pad(y, (context * HOP, block))
    predictions = []
    for start in range(0, len(y), emit * HOP):
        _check(cancel)
        progress(10 + round(70 * start / len(y)))
        window = samples[start:start + block].reshape(1, block, 1)
        notes, onsets = model.run(['StatefulPartitionedCall:1', 'StatefulPartitionedCall:2'],
                                  {model.get_inputs()[0].name: window})
        predictions.append(np.stack([notes, onsets])[:, 0, context:context + emit])
    notes, onsets = np.concatenate(predictions, axis=1)[:, :(len(y)+HOP-1)//HOP]
    # Select one supported line, favoring continuity over switching to a chord tone.
    keys = np.arange(21, 109)
    pitches = np.zeros(len(notes), dtype=int)
    strength = np.zeros(len(notes))
    previous = 0
    for i, row in enumerate(notes):
        weight = row + .12*onsets[i] + .08*((keys >= 55) & (keys <= 85))
        if previous:
            weight += .12 * np.maximum(0, 1-abs(previous-keys)/12)
        index = np.argmax(weight)
        if row[index] >= .26:
            pitches[i] = keys[index]
            strength[i] = onsets[i, index]
        previous = pitches[i]
    attacks = np.zeros(len(notes), dtype=bool)
    attacks[1:-1] = ((strength[1:-1] >= .55) & (strength[1:-1] > strength[:-2])
                     & (strength[1:-1] >= strength[2:]) & (pitches[1:-1] == pitches[:-2]))
    power = np.sqrt(np.mean(np.pad(y, (0, len(notes)*HOP-len(y))).reshape(-1, HOP)**2, axis=1))
    return pitches, power, attacks
