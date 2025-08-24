#!/usr/bin/env python3
"""
Gesture Controlled Volume with OpenCV + MediaPipe
-------------------------------------------------
Controls system volume by measuring the distance between the thumb tip and index fingertip.

Gestures:
- Pinch (thumb-index distance) to change volume.
- Hold your hand steady for ~0.2s to apply changes smoothly.
- Optional: Close fist (no landmarks reliably visible) pauses updates.

Dependencies (install with pip):
    pip install opencv-python mediapipe comtypes pycaw # (Windows)
    # On macOS/Linux: pycaw/comtypes aren't required.
    # Linux may need: sudo apt-get install pulseaudio-utils  (for pactl) or ensure PipeWire's pactl is present.

Run:
    python gesture_volume.py

Keys:
    q - quit
"""

import sys
import time
import math
import platform
import subprocess
from dataclasses import dataclass

import cv2
import numpy as np

try:
    import mediapipe as mp
except Exception as e:
    raise SystemExit("Mediapipe is required. Install with: pip install mediapipe") from e


# -------------- Platform Volume Backends --------------

class VolumeBackend:
    """Abstract volume backend with 0..100 percentage."""
    def get(self) -> float:
        raise NotImplementedError

    def set(self, percent: float) -> None:
        raise NotImplementedError


class WindowsVolumeBackend(VolumeBackend):
    def __init__(self):
        try:
            from comtypes import CLSCTX_ALL  # type: ignore
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore
        except Exception as e:
            raise SystemExit("Windows volume control requires: pip install pycaw comtypes") from e
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        self._volume = interface.QueryInterface(IAudioEndpointVolume)
        self._min, self._max, _ = self._volume.GetVolumeRange()  # typically (-65.25, 0.0, 0.03125)

    def get(self) -> float:
        cur_db = self._volume.GetMasterVolumeLevel()
        pct = (cur_db - self._min) / (self._max - self._min) * 100.0
        return float(np.clip(pct, 0, 100))

    def set(self, percent: float) -> None:
        percent = float(np.clip(percent, 0, 100))
        db = self._min + (percent / 100.0) * (self._max - self._min)
        self._volume.SetMasterVolumeLevel(db, None)


class MacOSVolumeBackend(VolumeBackend):
    def get(self) -> float:
        # osascript -e "output volume of (get volume settings)"
        try:
            out = subprocess.check_output(
                ["osascript", "-e", "output volume of (get volume settings)"],
                text=True
            ).strip()
            return float(np.clip(float(out), 0, 100))
        except Exception:
            return 0.0

    def set(self, percent: float) -> None:
        percent = float(np.clip(percent, 0, 100))
        subprocess.call(["osascript", "-e", f"set volume output volume {int(round(percent))}"])


class LinuxVolumeBackend(VolumeBackend):
    def __init__(self):
        # Assumes PulseAudio/PipeWire with pactl. Uses @DEFAULT_SINK@
        # You can customize sink name if needed.
        # Ensure pactl exists.
        try:
            subprocess.check_call(["pactl", "--version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            raise SystemExit("Linux volume control requires 'pactl' in PATH (PulseAudio/PipeWire).") from e

    def get(self) -> float:
        try:
            out = subprocess.check_output(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], text=True)
            # Example line: "Volume: front-left: 65536 / 100% / 0.00 dB,   front-right: 65536 / 100% / 0.00 dB"
            # Extract first percentage occurrence.
            import re
            m = re.search(r"(\d+)%", out)
            if m:
                return float(np.clip(float(m.group(1)), 0, 100))
        except Exception:
            pass
        return 0.0

    def set(self, percent: float) -> None:
        percent = float(np.clip(percent, 0, 100))
        subprocess.call(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{int(round(percent))}%"])


def make_backend() -> VolumeBackend:
    system = platform.system().lower()
    if "windows" in system:
        return WindowsVolumeBackend()
    elif "darwin" in system:
        return MacOSVolumeBackend()
    elif "linux" in system:
        return LinuxVolumeBackend()
    else:
        raise SystemExit(f"Unsupported OS for volume control: {system}")


# -------------- Hand Tracking + Mapping --------------

mp_hands = mp.solutions.hands
mp_draw = mp.solutions.drawing_utils
mp_styles = mp.solutions.drawing_styles

@dataclass
class Config:
    camera_index: int = 0
    min_detect_conf: float = 0.6
    min_track_conf: float = 0.6
    smooth_factor: float = 0.5   # Exponential moving average for stability (0..1)
    pinch_min: float = 25.0      # Minimum pixel distance mapped to 0% volume
    pinch_max: float = 250.0     # Maximum pixel distance mapped to 100% volume
    show_help: bool = True
    draw_overlay: bool = True


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def map_distance_to_percent(d: float, dmin: float, dmax: float) -> float:
    # Clamp and map to 0..100, with gentle curve (ease-out) for fine control near low volumes.
    d = float(np.clip(d, dmin, dmax))
    t = (d - dmin) / (dmax - dmin + 1e-9)
    # Ease-out cubic
    t = 1 - pow(1 - t, 3)
    return float(t * 100.0)


def main():
    cfg = Config()
    cap = cv2.VideoCapture(cfg.camera_index)
    if not cap.isOpened():
        raise SystemExit("Could not open webcam. Try a different camera_index in Config.")
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)

    backend = make_backend()
    target_pct = backend.get()
    smooth_pct = target_pct

    last_update = time.time()

    with mp_hands.Hands(
        model_complexity=0,
        max_num_hands=1,
        min_detection_confidence=cfg.min_detect_conf,
        min_tracking_confidence=cfg.min_track_conf
    ) as hands:

        while True:
            ok, frame = cap.read()
            if not ok:
                break

            frame = cv2.flip(frame, 1)
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            result = hands.process(rgb)

            h, w = frame.shape[:2]

            pinch_distance = None
            index_tip = None
            thumb_tip = None

            if result.multi_hand_landmarks:
                for handLms in result.multi_hand_landmarks:
                    lm = handLms.landmark
                    ix, iy = int(lm[8].x * w), int(lm[8].y * h)   # index fingertip
                    tx, ty = int(lm[4].x * w), int(lm[4].y * h)   # thumb tip
                    index_tip = (ix, iy)
                    thumb_tip = (tx, ty)
                    pinch_distance = math.hypot(ix - tx, iy - ty)

                    if cfg.draw_overlay:
                        mp_draw.draw_landmarks(
                            frame, handLms, mp_hands.HAND_CONNECTIONS,
                            mp_styles.get_default_hand_landmarks_style(),
                            mp_styles.get_default_hand_connections_style()
                        )

            if pinch_distance is not None:
                # Map distance to volume percent, then smooth.
                target_pct = map_distance_to_percent(pinch_distance, cfg.pinch_min, cfg.pinch_max)
                smooth_pct = lerp(smooth_pct, target_pct, cfg.smooth_factor)

                # Throttle OS calls to ~20 Hz
                now = time.time()
                if now - last_update > 0.05:
                    backend.set(smooth_pct)
                    last_update = now

                # Draw UI
                if cfg.draw_overlay:
                    # Line between thumb & index
                    if index_tip and thumb_tip:
                        cv2.line(frame, index_tip, thumb_tip, (255, 255, 255), 2)
                        cv2.circle(frame, index_tip, 10, (0, 255, 0), -1)
                        cv2.circle(frame, thumb_tip, 10, (0, 255, 0), -1)

                    # Volume bar
                    bar_x = 60
                    bar_y = 120
                    bar_h = 300
                    bar_w = 20
                    cv2.rectangle(frame, (bar_x, bar_y), (bar_x + bar_w, bar_y + bar_h), (200, 200, 200), 2)
                    filled = int((smooth_pct / 100.0) * bar_h)
                    cv2.rectangle(frame, (bar_x, bar_y + bar_h - filled), (bar_x + bar_w, bar_y + bar_h), (0, 255, 0), -1)

                    # Text
                    cv2.putText(frame, f"Volume: {smooth_pct:5.1f}%", (40, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255,255,255), 2)
                    cv2.putText(frame, f"Pinch dist: {pinch_distance:5.1f}px", (40, 100), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255,255,255), 2)

                    # Scale markers
                    for p in [0, 25, 50, 75, 100]:
                        y = int(bar_y + bar_h - (p/100.0)*bar_h)
                        cv2.line(frame, (bar_x + bar_w + 4, y), (bar_x + bar_w + 24, y), (200,200,200), 1)
                        cv2.putText(frame, f"{p}%", (bar_x + bar_w + 30, y+4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (220,220,220), 1)

            else:
                # No hand detected
                cv2.putText(frame, "Show one hand. Pinch thumb + index to control volume.", (40, 60),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255,255,255), 2)

            if cfg.show_help:
                cv2.putText(frame, "q: quit  |  Adjust sensitivity: edit pinch_min/max in code", (40, h - 30),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255,255,255), 2)

            cv2.imshow("Gesture Volume Control", frame)
            if cv2.waitKey(1) & 0xFF == ord('q'):
                break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
