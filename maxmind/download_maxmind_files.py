"""Download and refresh MaxMind GeoLite2 databases for this workspace."""

from __future__ import annotations

import argparse
import hashlib
import logging
import shutil
import tarfile
from pathlib import Path

import requests


BASE_DIR = Path(__file__).resolve().parent.parent
LOGGER_NAME = "bitcoin_network_mapper.maxmind"
DATABASES = {
    "GeoLite2-ASN": (
        "https://download.maxmind.com/geoip/databases/GeoLite2-ASN/download?suffix=tar.gz",
        "https://download.maxmind.com/geoip/databases/GeoLite2-ASN/download?suffix=tar.gz.sha256",
    ),
    "GeoLite2-City": (
        "https://download.maxmind.com/geoip/databases/GeoLite2-City/download?suffix=tar.gz",
        "https://download.maxmind.com/geoip/databases/GeoLite2-City/download?suffix=tar.gz.sha256",
    ),
    "GeoLite2-Country": (
        "https://download.maxmind.com/geoip/databases/GeoLite2-Country/download?suffix=tar.gz",
        "https://download.maxmind.com/geoip/databases/GeoLite2-Country/download?suffix=tar.gz.sha256",
    ),
}


def configure_logging(level: int) -> logging.Logger:
    """Return a configured logger."""
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    return logger


def read_url(url: str, account_id: str, license_key: str) -> bytes:
    """Read and return the response bytes for a MaxMind URL."""
    response = requests.get(
        url,
        auth=(account_id, license_key),
        timeout=120,
        headers={"User-Agent": "bitcoin-network-mapper/1.0"},
    )
    response.raise_for_status()
    return response.content


def sha256sum(path: Path) -> str:
    """Return the SHA256 digest for a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def clean_existing_target(download_dir: Path, database_name: str, logger: logging.Logger) -> None:
    """Remove existing extracted directories for a database."""
    for path in download_dir.iterdir():
        if not path.name.startswith(database_name):
            continue
        if path.is_file() and path.suffix == ".gz":
            continue
        if path.is_dir():
            shutil.rmtree(path)
            logger.info("Removed stale directory %s", path)
        elif path.is_file():
            path.unlink()
            logger.info("Removed stale file %s", path)


def download_database(
    database_name: str,
    archive_url: str,
    checksum_url: str,
    download_dir: Path,
    account_id: str,
    license_key: str,
    logger: logging.Logger,
) -> None:
    """Download, verify, and extract one MaxMind database."""
    archive_path = download_dir / f"{database_name}.tar.gz"
    archive_path.write_bytes(read_url(archive_url, account_id, license_key))
    expected_hash = read_url(checksum_url, account_id, license_key).decode("utf-8").split()[0]
    actual_hash = sha256sum(archive_path)
    if actual_hash != expected_hash:
        archive_path.unlink(missing_ok=True)
        raise ValueError(f"Checksum mismatch for {database_name}")

    clean_existing_target(download_dir, database_name, logger)
    with tarfile.open(archive_path) as archive:
        archive.extractall(download_dir)
    archive_path.unlink(missing_ok=True)
    logger.info("Refreshed %s", database_name)


def build_parser() -> argparse.ArgumentParser:
    """Return the CLI parser."""
    parser = argparse.ArgumentParser(description="Refresh MaxMind GeoLite2 databases.")
    parser.add_argument("--account-id", required=True, help="MaxMind account ID")
    parser.add_argument("--license-key", required=True, help="MaxMind license key")
    parser.add_argument(
        "--dir",
        default=str(BASE_DIR / "maxmind_databases"),
        help="Destination directory for extracted databases",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging level",
    )
    return parser


def main() -> None:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args()
    logger = configure_logging(getattr(logging, args.log_level))
    download_dir = Path(args.dir).expanduser().resolve()
    download_dir.mkdir(parents=True, exist_ok=True)

    for database_name, (archive_url, checksum_url) in DATABASES.items():
        try:
            download_database(
                database_name=database_name,
                archive_url=archive_url,
                checksum_url=checksum_url,
                download_dir=download_dir,
                account_id=args.account_id,
                license_key=args.license_key,
                logger=logger,
            )
        except (requests.RequestException, OSError, tarfile.TarError, ValueError) as exc:
            raise SystemExit(f"Failed to refresh {database_name}: {exc}") from exc


if __name__ == "__main__":
    main()
