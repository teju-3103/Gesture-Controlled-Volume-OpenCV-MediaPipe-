# Gesture Controlled Volume (OpenCV + MediaPipe)

## Install
**Windows**
```
pip install opencv-python mediapipe comtypes pycaw
```
**macOS**
```
pip install opencv-python mediapipe
```
**Linux**
```
pip install opencv-python mediapipe
# Ensure pactl is installed (PulseAudio/PipeWire). On Debian/Ubuntu:
sudo apt-get install -y pulseaudio-utils
```

## Run
```
python gesture_volume.py
```
Press `q` to quit.

### Tune sensitivity
Open the script and edit in `Config`:
- `pinch_min`: distance (px) mapped to 0% volume (closer fingers -> lower volume).
- `pinch_max`: distance (px) mapped to 100% volume.
- `smooth_factor`: 0..1 smoothing (higher = snappier).
