import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import issue_form  # noqa: E402

BODY = """### Publisher display name

Example Dev

### Title

Jag Demo

### Description

Line one.

Line two with `code`.

### Port of

_No response_

### Media

- [x] rom (cartridge / BJL / skunkboard ROM)
- [ ] cd (Jaguar CD image)

### Assets

```
ntsc | NTSC ROM | https://github.com/example-dev/jag-demo/releases/download/v1/jag.j64
```
"""


class ParseTests(unittest.TestCase):
    def test_fields_and_no_response(self):
        f = issue_form.parse(BODY)
        self.assertEqual(f["Publisher display name"], "Example Dev")
        self.assertEqual(f["Title"], "Jag Demo")
        self.assertEqual(f["Description"], "Line one.\n\nLine two with `code`.")
        self.assertEqual(f["Port of"], "")

    def test_crlf_and_empty(self):
        f = issue_form.parse("### Title\r\n\r\nJag Demo\r\n\r\n### License\r\n\r\nMIT\r\n")
        self.assertEqual(f, {"Title": "Jag Demo", "License": "MIT"})
        self.assertEqual(issue_form.parse(""), {})
        self.assertEqual(issue_form.parse(None), {})

    def test_first_heading_wins(self):
        f = issue_form.parse("### Title\n\nReal\n\n### Description\n\ntext\n\n### Title\n\nFake\n")
        self.assertEqual(f["Title"], "Real")

    def test_checked_and_lines(self):
        f = issue_form.parse(BODY)
        self.assertEqual(issue_form.checked(f["Media"]), ["rom (cartridge / BJL / skunkboard ROM)"])
        self.assertEqual(issue_form.lines(f["Assets"]),
                         ["ntsc | NTSC ROM | https://github.com/example-dev/jag-demo/releases/download/v1/jag.j64"])

    def test_md_neutralises_markup(self):
        out = issue_form.md("@everyone `x`\n[link](https://evil.example)")
        self.assertTrue(out.startswith("`") and out.endswith("`"))
        self.assertNotIn("\n", out)
        self.assertEqual(out.count("`"), 2)

    def test_outputs_stay_on_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out")
            issue_form.write_outputs({"title": "Nice\nstatus=ok", "status": "rejected"}, path)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read().splitlines(), ["title=Nice status=ok", "status=rejected"])


if __name__ == "__main__":
    unittest.main()
