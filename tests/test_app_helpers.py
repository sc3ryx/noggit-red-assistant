import unittest

import app


class WorkspaceListingTest(unittest.TestCase):
    def test_short_listing_is_full(self):
        files = ["a.adt", "b.adt"]
        self.assertEqual(app._workspace_listing(files), "a.adt, b.adt")

    def test_long_listing_is_capped_with_hint(self):
        files = [f"unpacked/map/tile_{i:04d}.adt" for i in range(1000)]
        out = app._workspace_listing(files)
        self.assertEqual(out.count("unpacked/map/"), 120)
        self.assertIn("(+880 more files", out)
        self.assertIn('folder="<subfolder>"', out)


if __name__ == "__main__":
    unittest.main()
