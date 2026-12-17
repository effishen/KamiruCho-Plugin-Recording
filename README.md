# KamiruCho Recording

This optional [KamiruCho](https://github.com/effishen/KamiruCho) plugin records continuous, scheduled or event video from assigned cameras. It writes short fragmented MP4 files, keeps a searchable SQLite catalogue and can copy clips to a separate storage volume.

## Setup

Use KamiruCho Core 0.1.0-dev.30 or later with plugin API 1. The Linux host needs Python 3.11 or later with SQLite and GStreamer bindings, Bubblewrap with user namespaces, GStreamer 1.22 or later with the good, bad and libav plugins, and FFprobe. On Ubuntu the extra packages include `python3-gi`, `gir1.2-gstreamer-1.0`, `gstreamer1.0-libav`, `bubblewrap` and `ffmpeg`.

1. As an administrator, open **Settings → Plugins → Add**. Choose the .kcp file from the release. You can also select a local package in **Discover**.
2. In **Recordings → Settings**, choose the cameras and whether to include audio. Video uses the shared main H.264 or H.265 (HEVC) stream. Supported audio is PCMA converted to AAC. If PCMA is missing when recording starts, the camera keeps recording video. If PCMA stops during capture, a sustained loss also switches recording to video only at a key frame. Core 0.1.0-dev.23 shows a warning for that camera in **Recordings → Settings**. When PCMA returns, a new clip starts with audio at a usable key frame. Earlier clips keep their original tracks. Check playback for audible sound. An audio track can carry silence.
3. Choose a retention policy. Click **Start recording**. You can close the browser. To end recording, choose **Stop recording**.
4. Open **Recordings** to filter by camera or local date, play a clip, change speed, protect a local copy or export an MP4. Clips appear when the recorder closes each segment, normally about every 20 seconds.

The worker has no camera credentials or network access. Grant History, Listen, Export and Delete separately in Core. Select clips for an incident to protect them. Use the timeline for synchronized review and the evidence editor for mute, region redaction and signed ZIP export.

Timeline times are local estimates. The recorder uses the video clock to place pictures within a recording and checks the final video duration when capture stops. If two samples would share a decode time or a source timestamp slips behind the previous sample, the writer adjusts the conflicting time before writing the MP4. Existing files stay unchanged. Buffering, device clock drift and network delay can affect alignment between cameras. Check the original clip before relying on a particular time.

## Video quality

Recording stores the camera's compressed video at the source resolution. The browser can play an HEVC recording through a local H.264 conversion up to 1080p. This leaves the original file and archive unchanged. Export the original for full quality. Its player must support the source codec. Turning off audio removes the audio track. Area redaction creates new video.

Update Core first. Under **Settings → Plugins → Updates**, review the Recording package. Updating during capture briefly restarts the writers. Check **Recordings → Settings** for a fresh save on each camera.

## Camera orientation

In **Settings → Cameras → Edit → Orientation**, choose the display adjustment. KamiruCho stores this setting locally. This closes the current segment on that camera. Capture resumes at the next usable key frame. A short gap can occur. New MP4 files carry the selected rotation or reflection in their display matrix. The original video stream and older clips stay unchanged. Use a player that supports MP4 display matrices.

## Storage

- Expand an assigned camera to override retention or set a local quota. An overnight schedule starts on the selected day. On event, use **Send event** to test capture. Each new trigger extends the recording.
- **Expire locally** removes unprotected clips after the selected window while the plugin runs. Choose 1, 3, 7 or 14 days. The default is 7 days. Each camera can inherit this setting or use its own window. Local retention never sets a deletion date for the archive.
- **Keep locally** disables automatic deletion. Monitor available space. The worker pauses when free space approaches the reserve.
- **Copy to archive** supports a dedicated local directory or an Ubuntu-mounted share. Open **Recordings → Settings → Storage → Add archive location**. Select the type and enter the host directory. For SMB, NFS or SSHFS, mount the share under `/mnt` or `/media` and grant the service user read and write access first. Keep credentials on the host. Use **Test location** and **Save location**, then select **Copy to archive** and apply. The default `media/archive` directory shares the workspace disk. Use a separate volume to free local space. The worker pairs the directory with a random marker. It verifies size, SHA-256 and metadata before removing an expired local copy. A missing or changed volume suspends archiving and preserves unarchived files. After pairing, local-only expiry is locked out.
- The archive keeps each MP4 with a JSON file containing its camera ID, times, size and digest. Use private storage with encryption where required. Files are plaintext. Checksums detect corruption and do not authenticate authorship.

The buffer requires a local Linux filesystem. The archive must support file and directory sync with hard links or an atomic no-replace rename. A returning worker attempts to salvage complete fragments from interrupted files. A crash can lose the unfinished fragment.

## Packaging

Use Python 3.11 or later from a clean checkout. The output file must be new.

```sh
python3 -IB package.py KamiruCho-Plugin-Recording.kcp
```

The builder reports the file SHA-256 for comparison with the release asset. Only install packages from sources you trust. A checksum detects corruption and cannot identify the publisher. See [Extension API 1](https://github.com/effishen/KamiruCho/blob/main/EXTENSIONS.md).

## License

GNU GPL version 3. See [LICENSE](LICENSE).
