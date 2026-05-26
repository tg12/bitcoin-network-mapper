"""MaxMind enrichment helpers."""

from __future__ import annotations

import ipaddress
from pathlib import Path

import maxminddb


class MaxMindEnricher:
    """Resolve IP addresses into ASN and location metadata."""

    def __init__(self, root: Path) -> None:
        """Prepare an enricher rooted at a MaxMind database directory."""
        self.root = root
        self.city_db = self._latest_match("City")
        self.asn_db = self._latest_match("ASN")

    def _latest_match(self, hint: str) -> Path | None:
        matches = [path for path in self.root.rglob("*.mmdb") if hint.lower() in path.name.lower()]
        if not matches:
            return None
        matches.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        return matches[0]

    def _current_db(self, hint: str, current: Path | None) -> Path | None:
        """Return an existing database path, refreshing cached paths when needed."""
        if current is not None and current.exists():
            return current
        refreshed = self._latest_match(hint)
        if hint == "City":
            self.city_db = refreshed
        elif hint == "ASN":
            self.asn_db = refreshed
        return refreshed

    def lookup(self, address: str) -> dict[str, object]:
        """Return MaxMind enrichment for the provided IP address."""
        try:
            ipaddress.ip_address(address)
        except ValueError:
            return {}

        payload: dict[str, object] = {}
        city_db = self._current_db("City", self.city_db)
        if city_db is not None:
            with maxminddb.open_database(str(city_db)) as reader:
                city = reader.get(address) or {}
            country = city.get("country") or {}
            city_names = (city.get("city") or {}).get("names") or {}
            location = city.get("location") or {}
            payload.update(
                {
                    "country_iso": country.get("iso_code"),
                    "country_name": (country.get("names") or {}).get("en"),
                    "city_name": city_names.get("en"),
                    "latitude": location.get("latitude"),
                    "longitude": location.get("longitude"),
                }
            )

        asn_db = self._current_db("ASN", self.asn_db)
        if asn_db is not None:
            with maxminddb.open_database(str(asn_db)) as reader:
                asn = reader.get(address) or {}
            payload.update(
                {
                    "asn": asn.get("autonomous_system_number"),
                    "asn_org": asn.get("autonomous_system_organization"),
                }
            )

        return {key: value for key, value in payload.items() if value is not None}
