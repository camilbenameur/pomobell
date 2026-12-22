"""Synthesize the two bells of src/pomobell/sounds. Needs FFmpeg. Usage: python make_sounds.py"""

import math
import struct
import subprocess
from pathlib import Path

RATE = 48_000
SOUNDS = Path(__file__).parent.parent / "src" / "pomobell" / "sounds"
LEAD_IN = 0.2  # seconds of silence, so that a slow listener does not miss the attack
LENGTH = 2.6
PEAK = 0.45

# (frequency ratio, loudness, seconds to fade by a factor e) of the partials of a small bell
PARTIALS = [(1.0, 1.0, 0.9), (2.0, 0.55, 0.6), (3.01, 0.3, 0.35), (4.2, 0.18, 0.2)]
# (seconds, hertz) of the strokes: rising to focus, falling to rest
BELLS = {
    "focus": [(0.0, 659.26), (0.22, 987.77)],
    "break": [(0.0, 783.99), (0.28, 587.33), (0.56, 392.00)],
}


def sample(strokes: list[tuple[float, float]], at: float) -> float:
    return sum(
        loudness
        * math.exp(-(at - begin) / fade)
        * math.sin(math.tau * pitch * ratio * (at - begin))
        for begin, pitch in strokes
        if at >= begin
        for ratio, loudness, fade in PARTIALS
    )


def render(strokes: list[tuple[float, float]]) -> bytes:
    wave = [sample(strokes, i / RATE - LEAD_IN) for i in range(int(LENGTH * RATE))]
    fade_out = int(0.1 * RATE)
    for i in range(fade_out):
        wave[-1 - i] *= i / fade_out
    scale = PEAK * 32767 / max(map(abs, wave))
    return b"".join(struct.pack("<h", round(value * scale)) for value in wave)


def main() -> None:
    SOUNDS.mkdir(parents=True, exist_ok=True)
    for name, strokes in BELLS.items():
        encode = f"ffmpeg -y -loglevel error -f s16le -ar {RATE} -ac 1 -i - -ac 2 -c:a libopus"
        encode += " -b:a 96k -frame_duration 20 -map_metadata -1 -fflags +bitexact"
        subprocess.run([*encode.split(), SOUNDS / f"{name}.ogg"], input=render(strokes), check=True)


if __name__ == "__main__":
    main()
