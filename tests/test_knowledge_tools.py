import asyncio
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import knowledge_tools
from knowledge_tools import (
    diagnose,
    _build_index,
    _doc_meta,
    _expand_terms,
    _search,
    get_document,
    search_knowledge,
)


def _run(coro):
    return asyncio.run(coro)


class KnowledgeToolsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="noggit_kb_tests_"))
        self.kb = self._tmp / "knowledge"
        self.kb.mkdir()
        (self.kb / "01_guide.md").write_text(
            "# Guide\n## Water in ADT\nMH2O keeps modern water data per chunk.\n"
            "MCLQ is legacy 3.3.5 water.\n## Terrain heights\nMCVT stores 145 floats.\n",
            encoding="utf-8",
        )
        (self.kb / "02_errors.md").write_text(
            "# Errors\n## Missing water in 9.2.7 client\nCause: MH2O flags mismatch after conversion.\n",
            encoding="utf-8",
        )
        _build_index(self.kb, self.kb / "_index.db")
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)

    def test_index_rebuilds_when_source_newer(self):
        db = self.kb / "_index.db"
        # Backdate the index so the newly written source is strictly newer
        # even on filesystems with coarse timestamps.
        old = time.time() - 60
        os.utime(db, (old, old))
        before = db.stat().st_mtime_ns
        (self.kb / "03_extra.md").write_text("# Extra\n## New chunk\nMFBO data.\n", encoding="utf-8")
        results = _search("MFBO", self.kb)
        self.assertTrue(results)
        self.assertGreater(db.stat().st_mtime_ns, before)

    def test_search_finds_section_by_english_term(self):
        results = _search("MCVT heights", self.kb)
        self.assertTrue(results)
        self.assertIn("Terrain heights", results[0]["section"])

    def test_search_expands_russian_query_to_mh2o(self):
        results = _search("как исправить воду на карте", self.kb)
        self.assertTrue(results)
        sections = " ".join(str(r["section"]) for r in results)
        self.assertIn("Water", sections)

    def test_search_attaches_metadata(self):
        (self.kb / "01_guide.md").write_text(
            "# Guide\n## Water in ADT\nMH2O keeps modern water data per chunk.\n",
            encoding="utf-8",
        )
        _build_index(self.kb, self.kb / "_index.db")
        results = _search("water", self.kb)
        top = results[0]
        self.assertIn("wow_version", top)
        self.assertIn("source", top)
        self.assertIn("credibility", top)
        self.assertIn("category", top)

    def test_search_falls_back_to_keyword_when_fts_empty(self):
        results = _search("zzz_unknown_term", self.kb)
        self.assertEqual(results, [])
        results = _search("conversion", self.kb)
        self.assertTrue(results)

    def test_expand_terms_synonyms(self):
        terms = _expand_terms("Исправить воду")
        self.assertIn("water", terms)
        self.assertIn("mh2o", terms)

    def test_doc_meta_defaults_and_auto_updates(self):
        meta = _doc_meta("_auto_updates")
        self.assertEqual(meta["credibility"], "unverified")
        self.assertEqual(_doc_meta("whatever")["category"], "general")
        self.assertEqual(
            _doc_meta("04_adt_format")["category"], "formats"
        )

    def test_real_kb_searches(self):
        results = _search("MH2O вода", knowledge_tools.KNOWLEDGE_DIR)
        self.assertTrue(results)
        results = _search("швы между тайлами", knowledge_tools.KNOWLEDGE_DIR)
        self.assertTrue(results)

    def test_search_knowledge_caps_results(self):
        with mock.patch.dict("os.environ", {}):
            results = _run(search_knowledge.invoke(query="вода MH2O"))
        self.assertLessEqual(len(results), 6)
        for item in results:
            self.assertLessEqual(len(str(item["text"])), 2600)
            self.assertIn("section", item)

    def test_get_document_by_stem(self):
        with mock.patch.object(knowledge_tools, "KNOWLEDGE_DIR", self.kb):
            result = _run(get_document.invoke(name="01_guide"))
        self.assertIn("MH2O", result["text"])
        self.assertEqual(result["doc"], "01_guide")

    def test_get_document_by_partial_name(self):
        with mock.patch.object(knowledge_tools, "KNOWLEDGE_DIR", self.kb):
            result = _run(get_document.invoke(name="errors"))
        self.assertIn("MH2O", result["text"])

    def test_get_document_unknown_lists_available(self):
        with mock.patch.object(knowledge_tools, "KNOWLEDGE_DIR", self.kb):
            with self.assertRaises(Exception) as ctx:
                _run(get_document.invoke(name="nonexistent_doc"))
        self.assertIn("nonexistent_doc", str(ctx.exception))
        self.assertIn("01_guide", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()


class RealKbQualityTests(unittest.TestCase):
    def test_water_symptom_hits_error_catalog(self):
        results = _search("почему пропадает вода в клиенте 9.2.7", knowledge_tools.KNOWLEDGE_DIR)
        self.assertTrue(results)
        self.assertIn("errors_catalog", str(results[0]["section"]))

    def test_mcvt_question_hits_chunk_reference(self):
        results = _search("как изменить высоты MCVT", knowledge_tools.KNOWLEDGE_DIR)
        self.assertTrue(results)
        self.assertIn("MCVT", str(results[0]["section"]))

    def test_wdt_reference_indexed(self):
        results = _search("WDT MAOF тайлы не открываются", knowledge_tools.KNOWLEDGE_DIR)
        self.assertTrue(results)
        self.assertTrue(any("wdt" in str(r["section"]).lower() for r in results))


class DiagnoseTests(unittest.TestCase):
    def test_water_symptom_matches_catalog(self):
        result = _run(diagnose("вода видна в Noggit, но в клиенте 9.2.7 её нет"))
        self.assertTrue(result)
        joined = " ".join(str(e["text"]) for e in result)
        self.assertIn("MH2O", joined)

    def test_english_symptom_matches(self):
        result = _run(diagnose("textures disappear when zooming out"))
        self.assertTrue(result)
        self.assertIn("текстуры", result[0]["symptom"].lower())

    def test_unknown_symptom_returns_empty(self):
        self.assertEqual(_run(diagnose("квантовая запутанность чанков xyzzy")), [])

    def test_empty_symptom_errors(self):
        with self.assertRaises(knowledge_tools.agents.ToolError):
            _run(diagnose("  "))
