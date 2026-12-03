"""Connect Tailscale on demand and release connections opened by GMS."""

from contextlib import closing, contextmanager
from ipaddress import ip_address, ip_network
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys


TAILNET = ip_network("100.64.0.0/10")


def run_tailscale(*arguments, timeout):
    executable = "tailscale"
    if os.name == "nt":
        programs = os.environ.get("ProgramW6432") or os.environ["ProgramFiles"]
        executable = str(Path(programs) / "Tailscale" / "tailscale.exe")
    try:
        return subprocess.run([executable, *arguments], capture_output=True,
                              text=True, encoding="utf-8", timeout=timeout)
    except FileNotFoundError as error:
        raise ValueError("Tailscale is not installed. Install it and sign in first.") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError("Tailscale timed out. Check the Tailscale app, then retry.") from error
    except OSError as error:
        raise ValueError(f"Could not run Tailscale: {error}") from error


def status():
    result = run_tailscale("status", "--json", timeout=10)
    try:
        state = json.loads(result.stdout)
    except ValueError as error:
        raise ValueError("Cannot reach the Tailscale service. Open the Tailscale app and check its status.") from error
    if not isinstance(state, dict) or not state.get("BackendState"):
        raise ValueError("Tailscale did not report its connection state")
    return state


def connected_status():
    state = status()
    if state["BackendState"] != "Running":
        raise ValueError("Connect this device to Tailscale first")
    return state


def last_user(leases):
    """An exclusive transaction is possible only when no GMS command holds a read lock."""
    try:
        leases.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            return False
        raise
    leases.commit()
    return True


def disconnect():
    print("Disconnecting Tailscale started by GitMusicSync.", flush=True)
    try:
        result = run_tailscale("down", timeout=10)
        if result.returncode:
            raise ValueError("Tailscale rejected the disconnect request")
    except ValueError as error:
        print(f"GitMusicSync: {error}. Check the Tailscale app.", file=sys.stderr)


@contextmanager
def tailscale_session(directory, *, keep=False):
    directory.mkdir(parents=True, exist_ok=True)
    # The control DB serializes start/stop. Commands hold a read lock on a
    # separate DB for their whole run, so process exit also releases the lock.
    with closing(sqlite3.connect(directory / "tailscale-control.sqlite3", timeout=60)) as control, \
            closing(sqlite3.connect(directory / "tailscale-users.sqlite3", timeout=0)) as leases:
        with control:
            control.execute("BEGIN IMMEDIATE")
            control.execute("CREATE TABLE IF NOT EXISTS connection (started_by_gms INTEGER NOT NULL)")
            control.execute("INSERT INTO connection SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM connection)")
            first = last_user(leases)
            if first:
                control.execute("UPDATE connection SET started_by_gms = 0")
                leases.execute("CREATE TABLE IF NOT EXISTS active (unused INTEGER)")
            state = status()["BackendState"]
            if state == "Stopped":
                print("Connecting Tailscale...", flush=True)
                try:
                    result = run_tailscale("up", timeout=30)
                    if result.returncode or status()["BackendState"] != "Running":
                        raise ValueError("Tailscale could not connect. Check your sign-in in the Tailscale app.")
                except (KeyboardInterrupt, ValueError):
                    # An interrupted up may already have requested a connection.
                    if first:
                        disconnect()
                    raise
                control.execute("UPDATE connection SET started_by_gms = 1")
            elif state != "Running":
                raise ValueError(f"Tailscale is {state}. Open the Tailscale app to finish connecting.")
            if keep:
                control.execute("UPDATE connection SET started_by_gms = 0")
            leases.execute("BEGIN")
            leases.execute("SELECT * FROM active").fetchall()
        try:
            yield
        finally:
            with control:
                control.execute("BEGIN IMMEDIATE")
                leases.rollback()
                owned, = control.execute("SELECT started_by_gms FROM connection").fetchone()
                if owned and last_user(leases):
                    control.execute("UPDATE connection SET started_by_gms = 0")
                    disconnect()


def checked_tailscale_ip(value):
    address = ip_address(value)
    if address not in TAILNET:
        raise ValueError("Use the Tailscale IPv4 address (100.64.0.0–100.127.255.255)")
    return str(address)


def local_tailscale_ip():
    for address in connected_status().get("TailscaleIPs") or []:
        if ip_address(address) in TAILNET:
            return address
    raise ValueError("No Tailscale IPv4 address is assigned to this device")
