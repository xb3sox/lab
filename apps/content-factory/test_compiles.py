import pathlib
import py_compile
import unittest

HERE = pathlib.Path(__file__).parent


class EveryModuleCompiles(unittest.TestCase):
    """main.py is never imported by the suite (it needs a DB at import), so a syntax error
    there passed every test once. Compile every module the image ships."""

    def test_compile(self):
        for f in sorted(HERE.glob("*.py")):
            with self.subTest(f=f.name):
                py_compile.compile(str(f), doraise=True)


if __name__ == "__main__":
    unittest.main()
