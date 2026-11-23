import ast
import pathlib
import unittest


def _load_same_origin():
    """main.py needs a DB at import, so compile just _same_origin from its source."""
    src = (pathlib.Path(__file__).parent / "main.py").read_text(encoding="utf-8")
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_same_origin")
    ns = {"Request": object}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "main.py", "exec"), ns)
    return ns["_same_origin"]


class Req:
    def __init__(self, **h):
        self.headers = {k.replace("_", "-"): v for k, v in h.items()}


class SameOrigin(unittest.TestCase):
    f = staticmethod(_load_same_origin())

    def test_same_origin_ok(self):
        self.assertTrue(self.f(Req(host="factory.lab.internal", origin="https://factory.lab.internal")))
        self.assertTrue(self.f(Req(host="factory.lab.internal", referer="https://factory.lab.internal/app/review")))

    def test_sibling_or_missing_refused(self):
        for h in ({"origin": "https://n8n.lab.internal"}, {"origin": "null"}, {},
                  {"referer": "https://evil.example/factory.lab.internal"},
                  {"origin": "https://factory.lab.internal.evil.example"}):
            with self.subTest(h=h):
                self.assertFalse(self.f(Req(host="factory.lab.internal", **h)))


if __name__ == "__main__":
    unittest.main()
