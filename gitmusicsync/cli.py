"""Pull selected music files from a read-only host."""

import argparse
from http.client import HTTPException
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.error import URLError

from .adapters.client_history import open_history
from .adapters.config import checked_port, config_path, read_config
from .adapters.files import Catalog, LocalLibrary
from .adapters.git_update import update
from .adapters.http_client import RemoteLibrary
from .adapters.http_server import serve
from .adapters.published_index import PublishedIndex
from .adapters.tailscale import local_tailscale_ip, tailscale_session
from .application.client import SyncOptions, sync
from .application.host import publish
from .cli_setup import setup
from .core.tracks import MODES, SOURCES, extensions, source_default


def add_extension_options(command):
    options = command.add_mutually_exclusive_group()
    options.add_argument("--alternate-extension", action="append", metavar=".opus",
                         help="use this format when a same-name copy in another format is unavailable")
    options.add_argument("--exact-extensions", action="store_const", const=[],
                         dest="alternate_extension", help="treat different extensions as separate files")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("update", help="update this Git checkout from GitHub")
    configure = commands.add_parser("setup", help="save host or client settings")
    roles = configure.add_subparsers(dest="role", required=True)
    host_setup = roles.add_parser("host")
    host_setup.add_argument("--root")
    host_setup.add_argument("--opus-root", help="publish a separate directory of Opus files")
    client_setup = roles.add_parser("client")
    client_setup.add_argument("--destination")
    client_setup.add_argument("--host")
    client_setup.add_argument("--mode", choices=MODES)
    client_setup.add_argument("--source", choices=SOURCES)
    client_setup.add_argument("--repair", action="store_true", help="enter the host token again")
    for role in (host_setup, client_setup):
        role.add_argument("--port", type=checked_port)
        role.add_argument("--config", type=Path)
    for name, help_text in (
        ("serve", "serve the music over Tailscale"),
        ("token", "show the host pairing token"),
        ("push", "scan one host directory and publish its changes"),
        ("fetch", "preview changes without copying or moving files"),
        ("pull", "download changes and archive tracks that left the selection"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--config", type=Path)
        if name in {"push", "fetch", "pull", "serve"}:
            command.add_argument("--keep-tailscale", action="store_true",
                                 help="leave a connection opened by GitMusicSync active after exit")
        if name in {"push", "fetch", "pull"}:
            command.add_argument("--source", choices=SOURCES)
        if name in {"fetch", "pull"}:
            command.add_argument("--mode", choices=MODES)
            add_extension_options(command)
    add_extension_options(client_setup)
    return parser


def host_roots(base, settings):
    roots = {"main": (base / settings["music_root"]).absolute()}
    if settings.get("opus_root"):
        roots["opus"] = (base / settings["opus_root"]).absolute()
    return roots


def host_index(base, settings):
    if not re.fullmatch(r"[a-f0-9]{32}", settings["library_id"]):
        raise ValueError("Invalid host library ID")
    return PublishedIndex(base / ("published-" + settings["library_id"] + ".sqlite3"))


def run_host(args, base, settings):
    roots = host_roots(base, settings)
    if args.command == "push":
        source = args.source or "main"
        if source not in roots:
            raise ValueError("Set the Opus directory with setup host --opus-root")
        publish(roots, host_index(base, settings), source, Catalog)
    else:
        index = host_index(base, settings)
        address = local_tailscale_ip(), checked_port(settings["port"])
        serve(address, roots, index, settings["library_id"], settings["token"])
    return 0


def run_client(args, base, settings):
    saved_source = settings.get("source", "main")
    source = args.source or saved_source
    mode = args.mode or (settings["mode"] if source == saved_source else source_default(source))
    alternates = args.alternate_extension
    if alternates is None:
        alternates = settings.get("alternate_extensions", [".opus"] if source == "opus" else [])
    options = SyncOptions(source, mode, args.command == "fetch", frozenset(extensions(alternates)))
    remote = RemoteLibrary(settings)
    root = (base / settings["destination"]).resolve()
    with open_history(root, source, dry_run=options.dry_run) as history:
        return sync(LocalLibrary(root), remote, history, options)


def dispatch(args):
    if args.command == "update":
        update()
        return 0
    if args.command == "setup":
        setup(args.role, args.config or config_path(args.role), args)
        return 0
    role = "host" if args.command in {"serve", "token", "push"} else "client"
    base, settings = read_config(args.config or config_path(role))
    if args.command == "token":
        print(settings["token"])
        return 0
    with tailscale_session(config_path(role).parent, keep=args.keep_tailscale):
        if role == "host":
            return run_host(args, base, settings)
        return run_client(args, base, settings)


def main():
    args = build_parser().parse_args()
    try:
        return dispatch(args)
    except KeyboardInterrupt:
        return 130
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr.strip(), file=sys.stderr)
        print("GitMusicSync: Git update failed. Check GitHub access and local branch state.", file=sys.stderr)
        return 1
    except (OSError, EOFError, URLError, HTTPException, ValueError, TypeError, KeyError,
            sqlite3.Error) as error:
        print(f"GitMusicSync: {error}", file=sys.stderr)
        return 1
