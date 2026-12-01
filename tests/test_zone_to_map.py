import tempfile
import unittest
from pathlib import Path
from unittest import mock

import paths_tools


class ZoneToMapTest(unittest.TestCase):
    def test_zones_resolve_to_continent(self):
        for zone, expected in (
            ("icecrown", "northrend"),
            ("Ледяная Корона", "northrend"),
            ("zul'drak", "northrend"),
            ("Sholazar Basin", "northrend"),
            ("un'goro crater", "kalimdor"),
            ("Кратер Ун'Горо", "kalimdor"),
            ("hellfire peninsula", "outland"),
            ("Полуостров Адского Пламени", "outland"),
            ("stormheim", "brokenisles"),
        ):
            resolved, note = paths_tools.resolve_zone_to_map(zone)
            self.assertEqual(resolved, expected, zone)
            self.assertTrue(note, zone)

    def test_continents_and_unknowns_pass_through(self):
        for name in ("northrend", "Northrend", "kalimdor", "какая-то неизвестная зона"):
            resolved, note = paths_tools.resolve_zone_to_map(name)
            self.assertEqual(resolved, name, name)
            self.assertEqual(note, "", name)

    def test_substring_zone_match(self):
        resolved, note = paths_tools.resolve_zone_to_map("icecrown citadel")
        self.assertEqual(resolved, "northrend")
        self.assertTrue(note)

    def test_locate_map_files_resolves_zone(self):
        with tempfile.TemporaryDirectory() as tmp:
            maps_root = Path(tmp) / "World" / "Maps" / "northrend"
            maps_root.mkdir(parents=True)
            (maps_root / "northrend_30_21.adt").write_bytes(b"\0")
            patcher = mock.patch.object(
                paths_tools,
                "load_paths",
                return_value={
                    "client_wotlk": tmp, "noggit_red": "", "upconverter": "", "upconverter_output": "",
                },
            )
            patcher.start()
            self.addCleanup(patcher.stop)
            result = asyncio_run(paths_tools.locate_map_files("Icecrown"))
            self.assertEqual(result["map"], "northrend")
            self.assertIn("northrend", result["note"])


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":
    unittest.main()
