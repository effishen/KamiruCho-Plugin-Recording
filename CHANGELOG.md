# Changelog

## 0.1.0-dev.11 · Development preview

- Build a reproducible .kcp file with Python alone. Core checks the SHA-256 checksum and asks you to review the source and permissions. No publisher keys are required.
- Update to Core 0.1.0-dev.30 or later before installing this package. Worker permissions are unchanged.

## 0.1.0-dev.10 · Development preview

- Prevent repeated or overlapping video and audio decode timestamps in new clips when a source clock catches up with an estimated timestamp. Keep the original compressed pictures and audio samples.
- Existing clips stay unchanged. Updating during capture briefly restarts the selected writers. Check for fresh saves in **Recordings → Settings**.

## 0.1.0-dev.9 · Development preview

- Keep saving video if the microphone stream is unavailable at startup or stops during capture. Once compatible audio returns, close the video-only clip and start a clip with sound at a key frame. The camera connection and the timeline carry on across the change.
- Report the audio track to Core 0.1.0-dev.23 so **Recordings → Settings** can show a per-camera warning and clear it on recovery.
- Updating during capture briefly restarts recording. Verify a fresh clip on each selected camera after the update.

## 0.1.0-dev.8 · Development preview

- Use 7 days by default for new installations. Choose 1, 3, 7 or 14 days globally or per camera.
- Report expired and archived clip IDs to Core so search results follow storage changes.
- Let Core enumerate eligible recordings for local indexing by camera and storage location. Listing the catalogue never mounts or reads the archive.

## 0.1.0-dev.7 · Development preview

- Account for buffered video at startup when placing new recordings on the timeline.
- Include the last picture in the final clip interval when recording stops. Keep earlier segment boundaries fixed.
- Use millisecond timing when recovering complete fragments after an interrupted write. Existing recordings and catalogue entries stay unchanged.

## 0.1.0-dev.6 · Development preview

- Accept original H.265 (HEVC) video from assigned cameras in addition to H.264. Use Core 0.1.0-dev.16 or later.
- Start HEVC capture at a random access picture and store compressed video in the MP4 hvc1 format. Retain orientation, optional audio and interrupted segment recovery.
- Save video without an audio track when a camera supplies no compatible audio at startup.
- Send small fragments to the filesystem immediately to improve recovery of low-bitrate streams after a worker crash.

## 0.1.0-dev.5 · Development preview

- Write per-camera orientation to new MP4 video tracks. Keep the camera bitstream intact.
- Accept the optional setting from Core 0.1.0-dev.14. Earlier hosts keep the original view.
- Check the GStreamer tag injector before installation.

## 0.1.0-dev.4 · Development preview

- Skip header-only H.264 buffers when closing a segment. Preserve complete pictures and the original audio policy.
- This applies to new recordings. Existing media and catalogue entries stay unchanged.

## 0.1.0-dev.3 · Development preview

- Require Core 0.1.0-dev.8 or later. Accept scheduling and event-driven stream starts, millisecond timing and per-camera retention limits.
- Support local and mounted-share checks, safe retries, timeline queries, protected incident notes, storage accounting and index recovery.
- Support the updated permissions and export tools in Core. The worker still runs without network or camera credentials.

## 0.1.0-dev.2

- Record shared H.264 video and optional PCMA audio into short MP4 segments.
- Add local expiry, protected clips, archive playback and recovery of complete fragments after interruption.
- Integrate the signed package with the KamiruCho administrator interface.

## 0.1.0-dev.1

- Accept closed segments, index by stable camera ID and time, and pin local copies.
- Add a configurable local window and a separate paired archive.
- Verify media and metadata before removing expired local copies.
- Run individual storage requests in an isolated process with explicit directory grants.
