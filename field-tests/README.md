# Field Tests

Real-world acoustic recordings captured in various environments.

## Subdirectories

| Directory | Description |
|---|---|
| `DJI/mavic/` | DJI Mavic Pro/Air motor noise profiles at various distances and flight modes |
| `DJI/mavic-pro/` | DJI Mavic Pro (FC220) sessions with per-WAV distance metadata |
| `DJI/mini-4-pro/` | DJI Mini 4 Pro (FC8482) sessions with per-WAV distance metadata |
| `DJI/mavic-bat-overlap/` | Mavic recordings overlapping with bat echolocation activity |
| `FPV/<size>inch_resampled/` | FPV quadcopter recordings by size (4, 5 and 7 inch), resampled to 16 kHz |
| `esp32-s3-onboard/` | Samples captured directly from Batear ESP32-S3 sensor nodes |
| `ambient/urban/` | Negative samples — city traffic, HVAC, pedestrian noise (no drones) |
| `ambient/urban/balcony/` | Negative samples — sounds that made a Batear node on a city balcony raise false alarms |
| `ambient/rural/` | Negative samples — wind, insects, birdsong (no drones) |
| `ambient/bat-sites/` | Negative samples — bat echolocation and nocturnal wildlife (no drones) |
| `ambient/fireworks/` | Negative samples — fireworks (impulsive noise events) |

## Recording Guidelines

- Format: WAV (16-bit PCM preferred)
- Minimum sample rate: 44.1 kHz (will be downsampled to 16 kHz for inference)
- Include metadata entry in `../metadata/samples.json` for every new file
