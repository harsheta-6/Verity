"""Optional portable Windows PostgreSQL, kept entirely in ignored .local files."""

import argparse
import base64
import hashlib
import json
import os
import platform
import secrets
import subprocess
import tarfile
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg

VERSION = "19.0.0-beta.20"
ARCHIVE_NAME = f"embedded-postgres-windows-x64-{VERSION}.tgz"
RUNTIME_URL = (
    f"https://registry.npmjs.org/@embedded-postgres/windows-x64/-/windows-x64-{VERSION}.tgz"
)
RUNTIME_SHA512 = (
    "s06KzQBUe9cqZuHlTUnqh2jKGJFsWu8Uy95Vi/CytBDx/kYVS7wRqVY7CyQBubkvSMdtzoNhew6cGEx0EZS3ZA=="
)
PORT = 55432


def local_paths() -> tuple[Path, Path, Path]:
    root = Path(__file__).resolve().parents[1]
    local = root / ".local"
    return root, local, local / "postgres" / "package" / "native" / "bin"


def download() -> None:
    if platform.system() != "Windows" or platform.machine().upper() not in {"AMD64", "X86_64"}:
        raise RuntimeError(
            "Portable runtime supports Windows x64; use external PostgreSQL elsewhere"
        )
    _, local, binaries = local_paths()
    local.mkdir(exist_ok=True)
    archive = local / ARCHIVE_NAME
    if not archive.exists():
        response = httpx.get(RUNTIME_URL, timeout=60)
        response.raise_for_status()
        content = response.content
        if base64.b64encode(hashlib.sha512(content).digest()).decode() != RUNTIME_SHA512:
            raise RuntimeError("PostgreSQL archive checksum mismatch")
        with archive.open("xb") as handle:
            handle.write(content)
    content_hash = base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
    if content_hash != RUNTIME_SHA512:
        raise RuntimeError("Cached PostgreSQL archive checksum mismatch")
    if not (binaries / "postgres.exe").exists():
        with tarfile.open(archive, "r:gz") as package:
            package.extractall(local / "postgres", filter="data")


def _run(binaries: Path, name: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    # A server child can inherit pipe handles after pg_ctl exits on Windows.
    # A file avoids blocking communicate() waiting for the long-lived child.
    _, local, _ = local_paths()
    with (local / f"tool-{uuid4()}.log").open("w+", encoding="utf-8") as output:
        result = subprocess.run(
            [str(binaries / f"{name}.exe"), *args],
            check=False,
            stdout=output,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            creationflags=flags,
        )
        output.seek(0)
        content = output.read()
    if check and result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, output=content, stderr=""
        )
    return subprocess.CompletedProcess(result.args, result.returncode, stdout=content, stderr="")


def start() -> None:
    root, local, binaries = local_paths()
    if not (binaries / "initdb.exe").exists():
        raise RuntimeError("Run python -m bench.local_postgres download first")
    credentials_path = local / "credentials.json"
    if credentials_path.exists():
        credentials = json.loads(credentials_path.read_text(encoding="utf-8"))
    else:
        credentials = {role: secrets.token_urlsafe(32) for role in ("admin", "owner", "reader")}
        with credentials_path.open("x", encoding="utf-8") as handle:
            json.dump(credentials, handle)
    password_path = local / "admin-password.txt"
    if not password_path.exists():
        with password_path.open("x", encoding="utf-8") as handle:
            handle.write(credentials["admin"])
    data = local / "postgres-data"
    if not (data / "PG_VERSION").exists():
        _run(
            binaries,
            "initdb",
            "-D",
            str(data),
            "-U",
            "postgres",
            "--pwfile",
            str(password_path),
            "--auth=scram-sha-256",
            "--encoding=UTF8",
            "--locale=C",
        )
    admin_url = f"postgresql://postgres:{credentials['admin']}@127.0.0.1:{PORT}"
    try:
        with psycopg.connect(admin_url + "/postgres", connect_timeout=3):
            running = True
    except psycopg.OperationalError:
        running = False
    if not running:
        _run(
            binaries,
            "pg_ctl",
            "-D",
            str(data),
            "-l",
            str(local / "postgres.log"),
            "-o",
            f"-h 127.0.0.1 -p {PORT} -c timezone=UTC",
            "-w",
            "-t",
            "30",
            "start",
        )
    with psycopg.connect(admin_url + "/postgres", autocommit=True, connect_timeout=5) as connection:
        if not connection.execute("SELECT 1 FROM pg_database WHERE datname = 'verity'").fetchone():
            connection.execute("CREATE DATABASE verity")
    env_path = root / ".env"
    if not env_path.exists():
        values = {
            "VERITY_ADMIN_DATABASE_URL": admin_url + "/verity",
            "VERITY_DATABASE_URL": f"postgresql://verity_owner:{credentials['owner']}@127.0.0.1:{PORT}/verity",
            "VERITY_ANALYTICS_DATABASE_URL": f"postgresql://verity_analytics:{credentials['reader']}@127.0.0.1:{PORT}/verity",
        }
        with env_path.open("x", encoding="utf-8") as handle:
            handle.write("# Local development credentials; generated and ignored by Git.\n")
            for key, value in values.items():
                handle.write(f"{key}={value}\n")
    print(
        json.dumps(
            {
                "status": "running",
                "host": "127.0.0.1",
                "port": PORT,
                "database": "verity",
                "credentials_printed": False,
            }
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("download", "start", "stop", "status"))
    args = parser.parse_args(argv)
    _, local, binaries = local_paths()
    try:
        if args.action == "download":
            download()
            print("Portable PostgreSQL downloaded and SHA-512 verified.")
        elif args.action == "start":
            start()
        else:
            result = _run(
                binaries,
                "pg_ctl",
                "-D",
                str(local / "postgres-data"),
                *(["-m", "fast", "-w", "stop"] if args.action == "stop" else ["status"]),
                check=False,
            )
            print(result.stdout.strip())
            return result.returncode
    except subprocess.CalledProcessError as exc:
        # Native tools receive no passwords as command arguments.
        print(f"PostgreSQL tool failed: {exc.stderr.strip() or exc.stdout.strip()}")
        return 1
    except (
        RuntimeError,
        OSError,
        subprocess.TimeoutExpired,
        httpx.HTTPError,
        psycopg.Error,
    ) as exc:
        print(f"Local PostgreSQL setup failed ({type(exc).__name__}). See docs/database.md.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
