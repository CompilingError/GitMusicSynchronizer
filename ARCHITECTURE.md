# GitMusicSync architecture

## M1 package boundaries

The Windows launchers run `git_music_sync.py`, which calls `gitmusicsync.cli`.
The CLI builds the dependencies for each command and maps exceptions to the
existing exit codes. `cli_setup.py` collects interactive setup choices.

- `core/tracks.py` contains track, path, and selection rules.
  `core/manifest.py` validates the v3 wire format and applies catalog deltas.
- `application/host.py` publishes one catalog. `application/client.py`
  coordinates a preview or pull. `application/reconcile.py` decides what to
  download, reuse, or archive. These modules work with operations supplied
  by the CLI and can be read without knowing the HTTP routes or SQL schema.
- `adapters/files.py` and `metadata.py` handle the music folders and tags.
  `published_index.py` owns the host index and journal. `client_history.py`
  owns the client transaction, tracked rows, library binding, and saved cursor.
- `adapters/http_server.py` and `http_client.py` handle the HTTP protocol.
  `tailscale.py` manages Tailscale connectivity. `git_update.py` handles the
  existing fast-forward Git update.
- `adapters/config.py` owns the settings files and the legacy token upgrade.
  `credentials.py` protects and recovers the token through Windows DPAPI.

## State and compatibility

The previous single-module entry point mixed command parsing, synchronization
decisions, data access, and transport. The package boundaries give each existing
responsibility an explicit owner. The options and format matching data belong
to one client operation and are released when it ends. The host index and
client history remain the respective owners of persistent state. The HTTP
server reads the published index and the Tailscale adapter retains ownership
of the connection and its existing lease files.

Publication keeps its SQLite transaction around the scan and index update.
The client holds its existing write transaction for a pull and advances the
remote cursor only when the pull succeeds. It can reuse successfully
installed tracks when retrying an incomplete pull. Preview uses read-only
history or an in-memory database and leaves the music directory untouched.
The SQLite schema, track paths, and HTTP manifest version are carried forward.

The host and client must recover the original token for display and bearer
authentication. The config adapter replaces the legacy JSON `token` field
with `token_dpapi`. The Windows user who saved the config can decrypt it.
The first successful read of a legacy config writes the encrypted replacement
in the same directory, preserving the pairing and other settings.
Setup and migration serialize the final replacement with a Windows mutex for
that config path. Migration checks the original contents under the mutex
before replacing the file, then rereads if setup saved a newer version.
