# GitMusicSync

[English documentation](#english-documentation)

## 中文介绍

GitMusicSync 用来在两台 Windows 电脑之间同步音乐。你可以继续用家里电脑上的 foobar2000 管理完整曲库，在笔记本上只保留收藏的歌曲，或同步指定目录里的全部音乐。它保留专辑和歌手的原有文件夹结构。即使人在外面，只要家里电脑开着并运行同步服务，就能通过 Tailscale 更新笔记本里的曲库，无需设置路由器端口转发。

### 为什么支持单独同步 Opus

我平时喜欢收藏音乐，家里的电脑上保留了不少 Hi-Res FLAC。这些文件比较占空间，我就用 foobar2000 把想带出门听的歌转成体积更小的 Opus，再通过局域网里的 FTP 服务器手动传到笔记本。曲库里套了好几层文件夹，每次加了新歌，都得自己找出哪些歌刚转好、哪些已经传过。歌越多，这件事就越费劲。

GitMusicSync 的灵感来自 Git。我想保留原来的目录结构，每次先看看有哪些变化，再把缺少或有更新的歌同步到笔记本。现在主机可以单独发布转好的 Opus 目录，笔记本按版本比对清单并下载有变化的文件。高解析度的原版可以继续留在家里的曲库，笔记本上则可以用较小的 Opus 副本。

### 它是怎么工作的

1. **选择要同步的歌。** 在 foobar2000 中给收藏歌曲的 `MOOD` 标签填入有效的日期时间，然后使用 `liked` 模式。想同步目录里的全部受支持音乐，可以用 `all`。
2. **在家里电脑发布清单。** 运行 `gms push`。第一次会建立索引，以后只对新增或发生变化的文件重新读取标签和计算校验值。运行 `gms serve` 后，笔记本可以通过 Tailscale 读取已发布的清单和下载文件。
3. **在笔记本预览并同步。** `gms fetch` 显示哪些歌曲会新增、更新或移出同步范围。`gms pull` 下载缺失或已变化的歌曲，保留相对目录结构。已同步的歌曲如果后来移出清单，会挪到 `abandoned/`。同步过一次后，笔记本可以按版本读取变更，主机无需为每次请求重新扫描曲库。

如果你把转码好的 Opus 单独放在一个目录，也可以把它设为同步来源。笔记本已有同目录、同名的 FLAC 时，可以保留本地 FLAC，只补下缺少本地版本的 Opus。

## English documentation

Use foobar2000 to tag your favourite songs on your home PC. Run `fetch` on your laptop to see the changes or `pull` to download them over Tailscale. Tracks keep their paths relative to the music directory you choose.

### Why I built it

I collect music and keep a lot of Hi-Res FLAC files on my home PC. They take up more space than I want to use on my laptop, so I convert the songs I want to take with me to Opus in foobar2000. I used to copy those files manually over FTP on my home network. As the library grew, it got harder to tell which tracks were new and which ones I had already copied across all those nested folders.

Git inspired the workflow. I wanted to see what had changed, then copy the missing or updated tracks while keeping the same folder structure. GitMusicSync lets me publish a separate folder of converted Opus files from my home PC and sync it to my laptop, even when I am away from home. The Hi-Res originals stay in my home library.

## Before you start

- Use Python 3.11 or later on both Windows PCs. Run `python --version` or `py -3 --version` to check.
- Connect both PCs to your private Tailscale network. Keep the home PC awake when you want to sync.
- Extract the same ZIP on each PC, then open PowerShell in the extracted folder.
- On the host, install Mutagen to index MP3, FLAC, M4A, Opus and other formats: `python -m pip install mutagen`. Use `py -3 -m pip install mutagen` if you launch Python with `py`. A library made entirely of WebM, MKA or MKV needs no extra tag reader.

## On the home PC

```powershell
.\gitmusicsync.cmd setup host
.\gitmusicsync.cmd token
.\gitmusicsync.cmd push
.\gitmusicsync.cmd serve
```

Enter the root of your music library. Accept port `8765` or choose a different one. Copy the token privately to the client. Leave the `serve` window open while syncing and use Ctrl+C to stop it. The server binds to the host's Tailscale IPv4 address and requires the pairing token for every request. Keep the token private. It grants read access to both modes.

The first `push` builds the index. Run `push` again whenever you change the selection or files in foobar2000. It checks paths and file stats, reads tags and hashes only for new or changed files, and publishes a new revision when the selection or file content changes. You can run it in a second PowerShell while `serve` is running. A failed push leaves the last published revision accessible. If you edit a file before a client downloads it, push again so the index matches the latest bytes.

If the laptop can reach the host with `tailscale ping` but `fetch` times out, check the host's Windows firewall. If an inbound rule is needed, scope it to TCP on your chosen port, to the Tailscale interface, and to the laptop's Tailscale IP. A home router port forward is unnecessary.

## On the laptop

```powershell
.\gitmusicsync.cmd setup client
.\gitmusicsync.cmd fetch
.\gitmusicsync.cmd pull
```

Enter the host's **Tailscale IPv4 address** (the `100.x.x.x` address), its port, and the host's token. Use a dedicated download directory. You can run either command with `--mode liked` or `--mode all` to override the saved selection for that run. Settings are saved under `%LOCALAPPDATA%\GitMusicSync`. Run `setup` again to edit them.

`push`, `fetch`, `pull` and `serve` check Tailscale first. If the installed
client is signed in and disconnected, GMS connects it before continuing.
If GMS opened the connection, it disconnects when the last GMS command exits,
including Ctrl+C. Connections already active before GMS are left active. Add
`--keep-tailscale` if you want a GMS-opened connection to stay active for other
apps. Initial sign-in and a stopped Windows Tailscale service are handled in
the Tailscale app. Forced termination may leave the connection active.

| Mode or output | Meaning |
|---|---|
| `liked` | Includes files whose embedded `MOOD` tag has a valid timestamp, such as `2026-11-30 13:10:43`. Missing, empty and invalid values are excluded. Formats without a supported tag reader are also excluded. |
| `all` | Includes supported music file extensions under the selected directory, regardless of the tags. |
| `A` / `M` | Download a missing song or update a previously synced file. |
| `D` | Move a tracked song out of the active directory and into `abandoned\`, keeping the same nested path. Existing archive entries get a numbered suffix on collision. |
| `?` | The host could not read this file's tags. Sync continues for other tracks and any existing copy of the flagged track stays where it is. |
| `!` | Report a problem, such as a different local file at the same path. |

`fetch` previews changes without writing. After the first successful `pull`, both commands request changes since the last successful revision for the selected source and mode. The client still checks its local files and can restore missing downloads even when there is no new revision. The host reads the published index for these requests. It scans music only on `push`. A switch from `all` to `liked` can archive previously synced files from that source. Use `fetch --mode liked` to preview the switch.

The client stages downloads under `.gitmusicsync/downloads/` as `.part` files.
On Windows that directory is Hidden so foobar2000's Media Library skips it.
It verifies the size and checksum before putting the file in the music folder,
and retries short Windows file locks during replacement and cleanup.

## Use a separate Opus folder

On the home PC, convert your selection into a second directory and keep the same relative paths. Configure it from a PowerShell window, then restart `serve` so it picks up the new source.

```powershell
.\gitmusicsync.cmd setup host --opus-root "I:\Music-Opus"
.\gitmusicsync.cmd push --source opus
```

On the laptop, try the Opus source with the existing download directory:

```powershell
.\gitmusicsync.cmd fetch --source opus
.\gitmusicsync.cmd pull --source opus
```

That source defaults to `all` because the folder can contain just the songs you converted. It defaults to treating `.opus` as an alternate extension. If the laptop already has `Album\Track.flac`, it skips the download of `Album\Track.opus` and keeps the FLAC. With no matching local copy, it downloads the Opus. Both the relative directory and filename stem must match. No conversion runs in GitMusicSync.

When syncing the main source, opt in with `--alternate-extension .opus`. This also skips an Opus file if the same publication contains a matching original. You can pass this option more than once, or use `--exact-extensions` to treat all extensions independently. To save the Opus source as the laptop's default, run `setup client --source opus --mode all`. Tracking for the two sources is separate, so an Opus-source pull leaves main-source downloads outside its selection in place.

To upgrade, finish the current pull, then extract the same new ZIP on both PCs and stop the old host service. Run `push` once on the host and start the new `serve`. The existing settings, pairing token and download history are reused.

## Install once from GitHub, then use gms update

On each PC, install Git for Windows and clone this repository into a permanent
folder outside the music library:

```powershell
git clone https://github.com/CompilingError/GitMusicSynchronizer.git "$env:USERPROFILE\Tools\GitMusicSync"
```

If the repository is private, sign in to GitHub when Git Credential Manager asks.
Add the checkout folder to your Windows **user Path** and open a new terminal.
Run `gms --help` to verify that the command is available from any directory.

For later versions, finish any active sync and stop the host's `serve` process
with Ctrl+C. Run `gms update` on both PCs, and then restart `gms serve` on the
host. The updater runs a fast-forward-only Git pull from `origin/main` and
stops if the checkout has local changes or divergent history. At startup the
program loads the updated code. Settings and the music library live outside the
program checkout, so the existing client and host setup can be reused.

## License

GitMusicSync is available under the [MIT License](LICENSE).
