# KamiruCho Recording

This optional [KamiruCho](https://github.com/effishen/KamiruCho) plugin records continuous video from assigned cameras. It writes short fragmented MP4 files, keeps a searchable SQLite catalogue and can copy clips to a separate storage volume.

## Setup

Use KamiruCho Core 0.1.0-dev.7 or later with plugin API 1. The Linux host needs Python 3.11 or later with SQLite and GStreamer bindings, Bubblewrap with user namespaces, GStreamer 1.22 or later with the good, bad and libav plugins, and FFprobe. On Ubuntu the extra packages include `python3-gi`, `gir1.2-gstreamer-1.0`, `gstreamer1.0-libav`, `bubblewrap` and `ffmpeg`.

1. As an administrator, open **Plugins → Add**. Choose the signed .kcp file from the release. You can also select a verified package in **Discover**.
2. In **Installed**, choose the cameras and whether to include audio. Video uses the shared main H.264 stream. Supported audio is PCMA converted to AAC.
3. Choose a retention policy. Click **Start recording**. You can close the browser. To end recording, choose **Stop recording**.
4. Open **Recordings** to filter by camera or local date, play a clip, change speed, protect a local copy or export an MP4. Clips appear when the recorder closes each segment, normally about every 20 seconds.

The worker has no camera credentials or network access. Administrators can access recordings. Viewer accounts are limited to their live permissions.

## Storage

- **Expire locally** removes unprotected clips after the selected window while the plugin runs. The default is 48 hours. Choose 24 for one day.
- **Keep locally** disables automatic deletion. Monitor available space. The worker pauses when free space approaches the reserve.
- **Copy to archive** needs one dedicated, empty directory granted by the server operator. Confirm the volume is mounted before first use. The worker pairs the directory with a random marker. It verifies size, SHA-256 and metadata before removing an expired local copy. A missing or changed volume suspends archiving and preserves unarchived files. After pairing, local-only expiry is locked out.
- The archive keeps each MP4 with a JSON file containing its camera ID, times, size and digest. Use private storage with encryption where required. Files are plaintext. Checksums detect corruption and do not authenticate authorship.

The buffer requires a local Linux filesystem. The archive must support file and directory sync and hard links. A returning worker attempts to salvage complete fragments from interrupted files. A crash can lose the unfinished fragment.

## Packaging

The runtime package contains the manifest and three Python modules. The publisher signs the payload with both Ed25519 and ML-DSA-65 using OpenSSL 3.5 or later. Core checks its pinned public keys before installation and on startup. Unsigned source checkouts do not run automatically.

## License

GNU GPL version 3. See [LICENSE](LICENSE).
