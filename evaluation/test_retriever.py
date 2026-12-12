import json
import pathlib
import tempfile
import unittest

from retriever import FOCUSED_DOCUMENT_TOKENS, focus_document, load_bm25_searcher


class RetrieverImportTest(unittest.TestCase):
    def test_loads_bm25_without_importing_unneeded_backends(self):
        with tempfile.TemporaryDirectory() as temp:
            upstream = pathlib.Path(temp)
            package = upstream / "searcher" / "searchers"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("raise RuntimeError('dense stack loaded')\n")
            (package / "base.py").write_text("class BaseSearcher: pass\n")
            (package / "bm25_searcher.py").write_text(
                "from .base import BaseSearcher\nclass BM25Searcher(BaseSearcher): pass\n"
            )
            self.assertEqual(load_bm25_searcher(upstream).__bases__[0].__name__, "BaseSearcher")


class CharacterTokenizer:
    def __call__(self, text, **_kwargs):
        return {"offset_mapping": [(index, index + 1) for index in range(len(text))]}

    def encode(self, text, **_kwargs):
        return text


class FocusedDocumentTest(unittest.TestCase):
    def test_excerpt_recovers_late_evidence_and_preserves_the_native_budget(self):
        source = "opening " * 1200 + "sought evidence in 1971. " * 30 + "footer " * 300
        standard = {"docid": "D", "text": source[:FOCUSED_DOCUMENT_TOKENS], "truncated": True}
        result = focus_document(source, standard, "When was the sought evidence recorded?", "", CharacterTokenizer())
        self.assertEqual(result["docid"], standard["docid"])
        self.assertTrue(result["truncated"])
        self.assertIn("sought evidence in 1971", result["text"])
        self.assertIn("opening ", result["text"])
        self.assertIn("[… ]", result["text"])
        self.assertLessEqual(len(result["text"]), FOCUSED_DOCUMENT_TOKENS)
        self.assertLessEqual(
            len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))),
            len(json.dumps(standard, ensure_ascii=False, separators=(",", ":"))),
        )

    def test_short_near_threshold_and_json_escape_heavy_documents_keep_the_prefix(self):
        tokenizer = CharacterTokenizer()
        for source, truncated in [
            ("short", False),
            ("x" * (FOCUSED_DOCUMENT_TOKENS + 512), True),
            ("x" * FOCUSED_DOCUMENT_TOKENS + ('"' * 10 + " sought evidence in 1971 ") * 300, True),
        ]:
            with self.subTest(source_length=len(source)):
                standard = {"docid": "D", "text": source[:FOCUSED_DOCUMENT_TOKENS], "truncated": truncated}
                self.assertIs(focus_document(source, standard, "What is sought evidence?", "", tokenizer), standard)


if __name__ == "__main__":
    unittest.main()
