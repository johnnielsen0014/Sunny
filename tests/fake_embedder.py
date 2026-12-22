"""A small, deterministic stand-in for the local embedding model, for tests.

Bag of words hashed into 1024 dimensions, with a few synonyms folded together so a test can show a match by
meaning rather than by the exact word.
"""

import hashlib
import re

SYNONYMS = {"database": "sqlite", "db": "sqlite", "storage": "sqlite", "colours": "theme", "colors": "theme",
            "dark": "theme", "commands": "shell", "terminal": "shell", "powershell": "shell"}
DIMS = 1024


class FakeEmbedder:
    name = "fake-bow"

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def _vec(self, text):
        if self.fail:
            raise RuntimeError("model download blocked")
        v = [0.0] * DIMS
        for w in re.findall(r"[a-z0-9]+", text.lower()):
            if len(w) < 3:
                continue
            w = SYNONYMS.get(w, w)
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % DIMS] += 1.0
        return v

    def documents(self, texts):
        self.calls += 1
        return [self._vec(t) for t in texts]

    def query(self, text):
        return self._vec(text)
