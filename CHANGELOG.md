# Changelog

## 0.1.0-dev.2 · Development preview

- Record shared H.264 video and optional PCMA audio into short MP4 segments.
- Add local expiry, protected clips, archive playback and recovery of complete fragments after interruption.
- Integrate the signed package with the KamiruCho administrator interface.

## 0.1.0-dev.1

- Accept closed segments, index by stable camera ID and time, and pin local copies.
- Add a configurable local window and a separate paired archive.
- Verify media and metadata before removing expired local copies.
- Run individual storage requests in an isolated process with explicit directory grants.
