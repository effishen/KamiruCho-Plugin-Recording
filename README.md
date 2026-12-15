# KamiruCho Recording

Optional storage worker for [KamiruCho](https://github.com/effishen/KamiruCho). This development preview accepts closed MP4 segments. It keeps recent footage locally and copies segments to a separately granted archive. It has no camera credentials, capture service, background timer or GUI. Core can inspect the manifest. It does not automatically run this worker.

## Storage policy

- The default local window is 48 hours, measured from the end of the segment. Set `hours` to 24 for one day. Pinned segments stay local.
- Pair one dedicated, empty archive directory. Check that the intended volume is mounted before pairing. The worker records a random volume marker. Later requests reject a missing or different marker.
- A sweep copies pending segments immediately. It removes an expired local copy only after verifying the archive, its SHA-256 digest, length and metadata. The archive retains the MP4 and a JSON file with the stable camera ID, start and end times, size and checksum.
- An unavailable destination can extend the local window. Without a paired archive, the worker retains local files. It reports low space and rejects new input at the configured reserve, initially 512 MiB. Keep the original input until the worker confirms success.
- Use a private, local Linux filesystem for the buffer. The archive must support hard links and file and directory sync. The worker never overwrites a conflicting archive file. Use separate storage with suitable access controls and encryption. Checksums detect corruption. The worker does not encrypt or sign media.

## Source runner

Use a reviewed checkout on Linux with Python 3.11 or later, SQLite and Bubblewrap. Run as an ordinary account. Prepare a dedicated, empty, owner-only buffer directory and a distinct archive directory. Keep both outside the checkout. Use `--buffer DIR` on each call. Add `--archive DIR` only for archive actions and `--input FILE` for one closed segment.

`./recording-worker` accepts one JSON object on standard input and returns one on standard output. All requests use integer `api` 1 and an `op` from the table below. Replies include `ok` and an error code on failure. The process exits after one request. Run a sweep regularly to process pending copies and retention.

| Operation | Other fields and grants |
|---|---|
| `describe`, `status` | Read version or local capacity, retention, counts and faults. |
| `configure` | Set `hours` from 1 to 168 or `reserveBytes`. |
| `pair` | Grant the intended archive. Pairing persists across runs. |
| `ingest` | Grant the input file and supply `camera` as a UUID, plus `start` and `end` in integer Unix seconds. Retry with identical content and times if interrupted. |
| `sweep` | Grant the paired archive. Optional `limit` from 1 to 256, default 64. A failed batch can include successful copies. |
| `list` | Newest first with optional `limit` and `offset`. |
| `pin` | Supply segment `id` and boolean `value`. |
| `verify` | Supply segment `id` and grant the archive if a remote copy is indexed. |

The caller must validate the input format, enforce camera assignments and handle retries. This preview expects a trusted, exclusive buffer and archive. Only the packaged worker code, system tools, granted storage and optional read-only input are visible inside the worker namespace. No network access is required.

## License

GNU GPL version 3. See [LICENSE](LICENSE).
