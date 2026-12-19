import os, re, shutil, subprocess, tempfile, unittest


class PageScriptTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_the_page_script_has_no_syntax_errors(self):
        """A stray apostrophe in one string takes the whole page down, and nothing else in the suite looks at the script."""
        s = open(os.path.join(os.path.dirname(__file__), "static", "index.html"), encoding="utf-8").read()
        js = "\n".join(re.findall(r"<script>(.*?)</script>", s, re.S))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f: f.write(js)
        try:
            r = subprocess.run(["node", "--check", f.name], capture_output=True, text=True, timeout=60)
        finally:
            os.unlink(f.name)
        self.assertEqual(r.returncode, 0, r.stderr[-600:])


if __name__ == "__main__":
    unittest.main()
