import ast
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class PythonDependencyTests(unittest.TestCase):
    def test_imports_use_only_the_standard_library_and_local_modules(self):
        source_dirs = (ROOT / "scripts", ROOT / "tests")
        root_modules = sorted(ROOT.glob("*.py"))
        sources = root_modules + sorted(
            path for directory in source_dirs for path in directory.rglob("*.py")
        )
        # Some scripts and test entry points import these modules by bare name.
        local_modules = {path.stem for path in root_modules}
        for directory in source_dirs:
            local_modules.add(directory.name)
            local_modules.update(path.stem for path in directory.glob("*.py"))
        allowed = sys.stdlib_module_names | local_modules
        violations = []

        for source in sources:
            tree = ast.parse(source.read_bytes(), filename=str(source))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    imports = [node.module]
                else:
                    continue
                for module in imports:
                    if module.split(".", 1)[0] not in allowed:
                        violations.append(f"{source.relative_to(ROOT)}:{node.lineno}: {module}")

        self.assertFalse(
            violations,
            "Python imports must use the standard library or an in-repo module:\n"
            + "\n".join(violations),
        )
