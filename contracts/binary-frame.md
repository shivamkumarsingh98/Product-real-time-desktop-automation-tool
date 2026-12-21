# Binary Media Frame Specification (v1)

Every binary WebSocket message carries a single **16-byte big-endian header** immediately followed by raw payload bytes.

## Header Layout (`struct.Struct(">BBHIQ")`)

| Offset | Size | Type | Field | Description |
|---:|---:|---|---|---|
| 0 | 1 | `uint8` | `version` | Must be `1`. Unknown versions MUST be rejected. |
| 1 | 1 | `uint8` | `kind` | Payload kind enum (see below). |
| 2 | 2 | `uint16` | `flags` | Bitmask of frame attributes. |
| 4 | 4 | `uint32` | `length` | Exact payload byte length (max 16 MiB). |
| 8 | 8 | `uint64` | `capture_ts_us` | Monotonic capture timestamp in microseconds. |

## Payload Kinds (`kind`)

| Value | Name | Format |
|---:|---|---|
| `1` | `frame_jpeg` | Full-frame or `app_only` composited JPEG image |
| `2` | `audio_pcm16_mono` | Signed 16-bit little-endian mono PCM audio |
| `3` | `crop_jpeg` | High-resolution cropped JPEG region |

## Flags Bitmask (`flags`)

| Bit | Value | Name | Meaning |
|---:|---:|---|---|
| 0 | `0x0001` | `app_only_masked` | Everything outside bound app windows is masked to solid black |
| 1 | `0x0002` | `heartbeat` | Periodic keep-alive frame emitted without visual change |
| 2 | `0x0004` | `speech_active` | Audio chunk passed local VAD speech energy check |

## Validation Rules

1. Total WebSocket binary message length MUST equal `16 + length`.
2. `length` MUST be `<= 16 * 1024 * 1024` (16 MiB) to prevent memory exhaustion.
3. Unknown `version` or unknown `kind` MUST cause the frame to be rejected without crashing the session.
4. Reserved flag bits (`flags & ~0x0007`) MUST be zero in v1.
