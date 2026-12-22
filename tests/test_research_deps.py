"""Study-only libraries stay out of the trading path.

requirements-research.txt lists libraries for R&D studies (lightgbm, statsmodels, ...). PROD
installs requirements.txt only, so an import of one of them from aether/ or a root script
would fail there. Studies under scripts/ may import them.
"""
import ast
import re
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent


def _research_modules():
    """Top-level import names of the packages in requirements-research.txt."""
    import_names = {"scikit-learn": "sklearn"}
    names = set()
    for line in (_REPO / "requirements-research.txt").read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*([A-Za-z0-9_.-]+)\s*==", line)
        if m:
            pkg = m.group(1).lower()
            names.add(import_names.get(pkg, pkg.replace("-", "_")))
    return names


def _imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module.split(".")[0]


def _trading_path_files():
    yield from sorted(_REPO.glob("*.py"))
    yield from sorted((_REPO / "aether").rglob("*.py"))


class ResearchDepsTest(unittest.TestCase):
    def test_the_research_list_is_read(self):
        mods = _research_modules()
        self.assertIn("lightgbm", mods)
        self.assertIn("sklearn", mods)

    def test_trading_path_does_not_import_research_libraries(self):
        mods = _research_modules()
        offenders = [f"{p.relative_to(_REPO)}: {name}"
                     for p in _trading_path_files()
                     for name in _imports(p) if name in mods]
        self.assertEqual(offenders, [], "study-only libraries imported on the trading path "
                                        "(PROD does not install requirements-research.txt)")


if __name__ == "__main__":
    unittest.main()
