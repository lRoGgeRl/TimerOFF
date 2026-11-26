"""Тёплые звуковые уведомления TimerOFF: три пресета и пользовательский WAV."""

from __future__ import annotations

import io
import math
import tempfile
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path

from core.paths import custom_wav_path

SAMPLE_RATE = 44100
CHANNELS = 2
ATTACK = 0.025
MASTER_FADE = 0.45
SILENCE_TAIL = 0.03
DETUNE_HZ = 1.5
MAX_PARTIAL_HZ = 900.0

VALID_TONES: tuple[str, ...] = ("1", "2", "3", "custom")


@dataclass(frozen=True)
class _Partial:
    harmonic: int
    weight: float
    decay_scale: float


@dataclass(frozen=True)
class _Note:
    frequency: float
    start: float
    decay: float
    gain: float = 1.0
    partials: tuple[_Partial, ...] = (
        _Partial(1, 1.0, 1.0),
        _Partial(2, 0.18, 0.42),
    )


_WARM_PARTIALS = (
    _Partial(1, 1.0, 1.0),
    _Partial(2, 0.18, 0.42),
)
_MARIMBA_PARTIALS = (
    _Partial(1, 1.0, 1.0),
    _Partial(4, 0.14, 0.25),
)

PRESET_ONE_DURATION = 1.00
PRESET_ONE_FADE = 0.26
PRESET_ONE_SILENCE = 0.02
PRESET_ONE_ARPEGGIO_STEP = 0.045

_PRESET_ONE_NOTES = (
    _Note(349.23, 0.000, 0.34, 1.0, _WARM_PARTIALS),
    _Note(440.00, PRESET_ONE_ARPEGGIO_STEP, 0.30, 0.85, _WARM_PARTIALS),
    _Note(523.25, 2 * PRESET_ONE_ARPEGGIO_STEP, 0.27, 0.75, _WARM_PARTIALS),
    _Note(659.25, 3 * PRESET_ONE_ARPEGGIO_STEP, 0.22, 0.35, _WARM_PARTIALS),
)
_PRESET_TWO_NOTES = (
    _Note(293.66, 0.0, 0.18, 1.0, _MARIMBA_PARTIALS),
    _Note(440.00, 0.11, 0.16, 0.82, _MARIMBA_PARTIALS),
)

_PRESETS: dict[str, tuple[float, float, tuple[_Note, ...]]] = {
    "1": (PRESET_ONE_DURATION, 0.30, _PRESET_ONE_NOTES),
    "2": (0.45, 0.30, _PRESET_TWO_NOTES),
}

_DROP_DURATION = 0.34
_DROP_VOLUME = 0.28
_DROP_START_HZ = 380.0
_DROP_END_HZ = 520.0
_DROP_SWEEP = 0.09
_DROP_DECAY = 0.11

_cached_files: dict[str, Path] = {}
_memory_async_supported: bool | None = None

# Постоянный модульный кэш WAV-байтов: SND_MEMORY | SND_ASYNC читает буфер
# асинхронно, поэтому временный bytes нельзя отдавать сборщику мусора.
_SOUND_CACHE: dict[str, bytes] = {}


def _s_attack(local: float) -> float:
    """Плавная S-атака 25 мс: нулевой наклон на старте исключает щелчок."""
    if local <= 0.0:
        return 0.0
    if local >= ATTACK:
        return 1.0
    u = local / ATTACK
    return u * u * (3.0 - 2.0 * u)


def _master_gain(
    t: float,
    duration: float,
    fade: float | None = None,
    silence: float | None = None,
) -> float:
    """Финальный master fade-out по приподнятому косинусу + короткая тишина.

    Для длинного пресета это ровно последние 450 мс, заканчивающиеся строгим
    нулём и 30 мс тишины; короткие пресеты получают пропорционально меньший,
    но столь же плавный хвост, чтобы ни один звук не обрывался ступенькой.
    Пресет «1» передаёт точные 260 мс затухания и 20 мс тишины.
    """
    if fade is None:
        fade = min(MASTER_FADE, max(0.05, duration * 0.45))
    if silence is None:
        silence = min(SILENCE_TAIL, max(0.005, duration * 0.08))
    fade_end = duration - silence
    if t >= fade_end:
        return 0.0
    fade_start = fade_end - fade
    if t <= fade_start:
        return 1.0
    u = (t - fade_start) / fade
    return 0.5 * (1.0 + math.cos(math.pi * u))


def _partial_gain(frequency: float, weight: float) -> float:
    """Гасит партиалы выше 900 Гц, оставляя лишь мягкий призвук атаки."""
    if frequency <= MAX_PARTIAL_HZ:
        return weight
    ratio = MAX_PARTIAL_HZ / frequency
    return weight * ratio * ratio


def _render_notes(
    duration: float,
    notes: tuple[_Note, ...],
    fade: float | None = None,
    silence: float | None = None,
) -> tuple[list[float], list[float]]:
    count = max(1, int(SAMPLE_RATE * duration))
    left = [0.0] * count
    right = [0.0] * count
    for note in notes:
        for partial in note.partials:
            frequency = note.frequency * partial.harmonic
            gain = _partial_gain(frequency, partial.weight) * note.gain
            if gain <= 0.0:
                continue
            decay = max(0.001, note.decay * partial.decay_scale)
            left_hz = max(20.0, frequency - DETUNE_HZ)
            right_hz = max(20.0, frequency + DETUNE_HZ)
            start_index = max(0, int(note.start * SAMPLE_RATE))
            for index in range(start_index, count):
                t = index / SAMPLE_RATE
                local = t - note.start
                envelope = _s_attack(local) * math.exp(-local / decay)
                envelope *= _master_gain(t, duration, fade, silence)
                value = gain * envelope
                if value == 0.0:
                    continue
                left[index] += value * math.sin(math.tau * left_hz * local)
                right[index] += value * math.sin(math.tau * right_hz * local)
    return left, right


def _render_drop() -> tuple[list[float], list[float]]:
    """Деликатная капля: свип 380→520 Гц за 90 мс и мягкое затухание."""
    count = max(1, int(SAMPLE_RATE * _DROP_DURATION))
    left = [0.0] * count
    right = [0.0] * count
    phase_left = 0.0
    phase_right = 0.0
    for index in range(count):
        t = index / SAMPLE_RATE
        sweep = min(1.0, t / _DROP_SWEEP)
        eased = sweep * sweep * (3.0 - 2.0 * sweep)
        frequency = _DROP_START_HZ + (_DROP_END_HZ - _DROP_START_HZ) * eased
        phase_left += math.tau * (frequency - DETUNE_HZ) / SAMPLE_RATE
        phase_right += math.tau * (frequency + DETUNE_HZ) / SAMPLE_RATE
        envelope = _s_attack(t) * math.exp(-t / _DROP_DECAY)
        envelope *= _master_gain(t, _DROP_DURATION)
        left[index] = envelope * math.sin(phase_left)
        right[index] = envelope * math.sin(phase_right)
    return left, right


def _encode_stereo(left: list[float], right: list[float], volume: float) -> bytes:
    """Нормализует стереопару в 16-bit и жёстко ограничивает сэмплы."""
    peak = 0.0
    for value in left:
        peak = max(peak, abs(value))
    for value in right:
        peak = max(peak, abs(value))
    scale = (volume * 32767.0 / peak) if peak > 0.0 else 0.0
    samples = array("h")
    for left_value, right_value in zip(left, right):
        left_sample = int(round(left_value * scale))
        right_sample = int(round(right_value * scale))
        samples.append(max(-32767, min(32767, left_sample)))
        samples.append(max(-32767, min(32767, right_sample)))

    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setnchannels(CHANNELS)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(samples.tobytes())
    return stream.getvalue()


def _preset_key(tone: str) -> str:
    return tone if tone in ("1", "2", "3") else "1"


def wav_bytes(tone: str = "1") -> bytes:
    """Синтезирует (и кэширует) выбранный пресет как стерео WAV 44.1 кГц/16-bit."""
    key = _preset_key(tone)
    cached = _SOUND_CACHE.get(key)
    if cached is not None:
        return cached

    if key == "3":
        left, right = _render_drop()
        data = _encode_stereo(left, right, _DROP_VOLUME)
    else:
        duration, volume, notes = _PRESETS[key]
        if key == "1":
            left, right = _render_notes(
                duration, notes, PRESET_ONE_FADE, PRESET_ONE_SILENCE
            )
        else:
            left, right = _render_notes(duration, notes)
        data = _encode_stereo(left, right, volume)
    _SOUND_CACHE[key] = data
    return data


def _custom_is_playable(path: Path) -> bool:
    try:
        with wave.open(str(path), "rb") as wav:
            return (
                wav.getnchannels() > 0
                and wav.getsampwidth() > 0
                and wav.getframerate() > 0
                and wav.getnframes() > 0
            )
    except (OSError, EOFError, wave.Error, ValueError):
        return False


def _play_from_file(data: bytes, winsound: object, key: str) -> None:
    """Резервный путь: асинхронное проигрывание из временного WAV-файла."""
    target = _cached_files.get(key)
    if target is None or not target.exists():
        target = Path(tempfile.gettempdir()) / f"Timeroff-chime-{key}.wav"
        try:
            target.write_bytes(data)
        except OSError:
            return
        _cached_files[key] = target
    try:
        winsound.PlaySound(  # type: ignore[attr-defined]
            str(target),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,  # type: ignore[attr-defined]
        )
    except (RuntimeError, TypeError, OSError):
        pass


def _play_custom(winsound: object) -> bool:
    """Играет пользовательский файл; False — если он удалён или повреждён."""
    path = custom_wav_path()
    if not _custom_is_playable(path):
        return False
    try:
        winsound.PlaySound(  # type: ignore[attr-defined]
            str(path),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,  # type: ignore[attr-defined]
        )
        return True
    except (RuntimeError, TypeError, OSError):
        return False


def play(tone: str = "1") -> None:
    """Проигрывает выбранный звук неблокирующе; на не-Windows молча выходит."""
    global _memory_async_supported
    try:
        import winsound
    except ImportError:
        return

    key = tone if tone in VALID_TONES else "1"
    if key == "custom" and _play_custom(winsound):
        return
    if key == "custom":
        key = "1"

    data = wav_bytes(key)
    if _memory_async_supported is not False:
        try:
            winsound.PlaySound(
                data,
                winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
            _memory_async_supported = True
            return
        except (RuntimeError, TypeError):
            # Python не поддерживает SND_MEMORY вместе с SND_ASYNC — кэшируем факт.
            _memory_async_supported = False
    _play_from_file(data, winsound, key)