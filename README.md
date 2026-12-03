# GitMusicSync

[English documentation](#english-documentation)

## 中文介绍

GitMusicSync 是个在两台 Windows 电脑之间同步音乐的小工具。曲库放在家里的电脑上，笔记本可以只同步收藏，也可以拉取指定目录里的全部音乐。同步时会保留原来的文件夹结构。出门后，只要家里的电脑开着、同步服务还在跑，就能通过 Tailscale 连回去，无需设置路由器端口转发。

### 开发缘起

本人平时会收藏一些歌，家里的电脑上攒了不少 Hi-Res FLAC 文件。原版我想留着，但笔记本空间有限，所以想带出去听的歌，我会先用 foobar2000 转成 Opus。以前得等笔记本连上家里的局域网，再用 FTP 手动传。碰上几层嵌套的专辑目录，每加几首歌就得对着两边的文件夹找一遍，看看哪些已经传过、哪些还没传。

从 Git 获取灵感：先看变化，再应用变化。我就照这个思路 Vibe Coding 了 GitMusicSync。转好的 Opus 可以单独放一个目录，沿用原来的文件夹结构。比如笔记本上已经有 `Album/Track.flac`，同步 Opus 时可以直接保留那份 FLAC，省得再传一份同目录、同名的 `Track.opus`。

### 工作流程

1. 在 foobar2000 里给收藏歌曲的 `MOOD` 标签填上有效的日期时间，然后用 `liked` 模式同步。想同步指定目录里所有受支持的音乐，就用 `all`。
2. 在家里的电脑上运行 `gms push`，把当前的歌曲清单发布出去。第一次会建索引，之后只给新增或改动的文件重新读标签、算校验值。运行 `gms serve` 后，笔记本就能通过 Tailscale 连进来。
3. 在笔记本上先用 `gms fetch` 看这次会变动哪些歌，再用 `gms pull` 下载缺的或有更新的文件。以前同步过的歌如果后来被移出清单，会挪到 `abandoned/`。完成首次同步后，笔记本按上次成功同步的版本号取变更，家里的电脑无需为每次请求重新扫库。

### 个人感想

Gpt的代码耦合度太高了，是我vibe coding的时候光顾着功能而没讲过规范。
目前的版本是临时用一下的程度，不适合后续维护开发，待重构。
我们chat老师写的中文介绍感觉还是缺少人味，看着怪怪的，后面都得重写。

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

`fetch` previews changes without writing to the music directory. After the first successful `pull`, both commands request changes since the last successful revision for the selected source and mode. The client still checks its local files and can restore missing downloads even when there is no new revision. The host reads the published index for these requests. It scans music only on `push`. A switch from `all` to `liked` can archive previously synced files from that source. Use `fetch --mode liked` to preview the switch.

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

GitMusicSync uses Windows DPAPI to encrypt saved pairing tokens for the
current Windows user. The first command that reads an older settings file
rewrites its token as ciphertext and keeps the existing pairing. Run setup
under the Windows account that will use GitMusicSync.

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
