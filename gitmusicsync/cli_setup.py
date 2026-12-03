"""Collect host and client setup choices and save them through the config adapter."""

from getpass import getpass
from pathlib import Path
import secrets

from .adapters.config import checked_port, read_config, save_config, valid_token
from .adapters.tailscale import checked_tailscale_ip
from .core.tracks import MODES, extensions, source_default


def input_default(label, previous=None):
    prompt = f"{label} [{previous}]" if previous is not None else label
    return input(prompt + ": ").strip() or previous


def host_settings(args, previous, port):
    source = args.root or input_default("Music directory", previous.get("music_root"))
    if not source:
        raise ValueError("Specify a music directory")
    root = Path(source.strip('"')).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Music root must be a directory")
    same_root = previous.get("music_root") == str(root)
    settings = {
        "music_root": str(root),
        "port": port,
        "token": previous.get("token") or secrets.token_urlsafe(32),
        "library_id": (previous.get("library_id") if same_root else None) or secrets.token_hex(16),
    }
    opus = args.opus_root or previous.get("opus_root")
    if opus:
        opus = Path(opus.strip('"')).expanduser().resolve(strict=True)
        if not opus.is_dir() or root.is_relative_to(opus):
            raise ValueError("The Opus root must be a directory distinct from the main root")
        settings["opus_root"] = str(opus)
    return settings


def client_settings(args, previous, port):
    target = args.destination or input_default("Download directory", previous.get("destination"))
    if not target:
        raise ValueError("Specify a download directory")
    destination = Path(target.strip('"')).expanduser().resolve()
    if destination.exists() and not destination.is_dir():
        raise ValueError("Download destination must be a directory")
    host = checked_tailscale_ip(args.host or input_default("Host Tailscale IPv4", previous.get("host")))
    same_host = host == previous.get("host")
    token = previous.get("token") if same_host and not args.repair else None
    if not token:
        token = getpass("Host pairing token (hidden): ").strip()
    if not valid_token(token):
        raise ValueError("Enter the pairing token printed by the host's token command")
    source = args.source or previous.get("source", "main")
    default_mode = previous.get("mode") if previous.get("source", "main") == source else None
    mode = args.mode or input_default("Mode (liked or all)", default_mode or source_default(source))
    if mode not in MODES:
        raise ValueError("Mode must be liked or all")
    config = {"host": host, "destination": str(destination), "port": port,
              "mode": mode, "token": token, "source": source}
    if args.alternate_extension is not None:
        config["alternate_extensions"] = extensions(args.alternate_extension)
    elif "alternate_extensions" in previous:
        config["alternate_extensions"] = previous["alternate_extensions"]
    return config


def setup(role, filename, args):
    filename = Path(filename).expanduser().resolve()
    recover = role == "client" and args.repair
    previous = read_config(filename, recover=recover)[1] if filename.exists() else {}
    port = checked_port(args.port or input_default("Port", previous.get("port", 8765)))
    build_settings = host_settings if role == "host" else client_settings
    save_config(filename, build_settings(args, previous, port))
    print(f"Saved {role} settings to {filename}")
