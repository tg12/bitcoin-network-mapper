"""Tests for MaxMind enrichment path handling."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.maxmind_geo import MaxMindEnricher


class _FakeReader:
    """Simple context manager returning a deterministic payload."""

    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def __enter__(self) -> _FakeReader:
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        return None

    def get(self, address: str) -> dict[str, object]:
        return self.payload


class MaxMindEnricherTests(unittest.TestCase):
    """Verify the enricher tolerates rotated database directories."""

    def test_lookup_refreshes_missing_cached_db_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            old_dir = root / "GeoLite2-ASN_20260421"
            new_dir = root / "GeoLite2-ASN_20260428"
            old_dir.mkdir()
            new_dir.mkdir()
            old_path = old_dir / "GeoLite2-ASN.mmdb"
            new_path = new_dir / "GeoLite2-ASN.mmdb"
            old_path.write_text("old", encoding="utf-8")
            new_path.write_text("new", encoding="utf-8")

            enricher = MaxMindEnricher(root)
            enricher.asn_db = old_path
            old_path.unlink()

            opened_paths: list[str] = []

            def _open_database(path: str) -> _FakeReader:
                opened_paths.append(path)
                return _FakeReader(
                    {
                        "autonomous_system_number": 64512,
                        "autonomous_system_organization": "Test ASN",
                    }
                )

            with patch("app.maxmind_geo.maxminddb.open_database", side_effect=_open_database):
                result = enricher.lookup("8.8.8.8")

            self.assertEqual(opened_paths, [str(new_path)])
            self.assertEqual(result["asn"], 64512)
            self.assertEqual(result["asn_org"], "Test ASN")
            self.assertEqual(enricher.asn_db, new_path)


if __name__ == "__main__":
    unittest.main()
