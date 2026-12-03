import pathlib
import tempfile
import unittest

from retriever import load_bm25_searcher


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


if __name__ == "__main__":
    unittest.main()
