"""Testes de .harness/bin/init.sh numa cópia do repositório."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class InitTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name) / "repo"
        for name in (".harness", ".claude"):
            shutil.copytree(ROOT / name, self.repo / name, ignore=shutil.ignore_patterns(".state", "__pycache__"))
        subprocess.run(["git", "init", "-q", self.repo], check=True, env=self.env())

    def env(self, **extra):
        keep = {k: v for k, v in os.environ.items()
                if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"}
        return {**keep, **extra}

    def init(self, **extra):
        # Outra pasta como ponto de partida: o script acha o repositório sozinho.
        done = subprocess.run([shutil.which("bash"), self.repo / ".harness/bin/init.sh"], cwd=self.repo.parent,
                              env=self.env(**extra), capture_output=True, text=True, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout

    def test_shows_browser_and_summary(self):
        code, out = self.init(CHROME_PATH=shutil.which("bash"))
        self.assertEqual(code, 0, out)
        self.assertIn(f"[init] navegador para testes: {shutil.which('bash')}\n", out)
        self.assertIn("[harness] início de sessão (init)\nautoteste rápido: ", out)
        self.assertIn("== Agora ==", out)

    def test_without_browser_still_works(self):
        code, out = self.init(CHROME_PATH="/nao/existe")
        self.assertEqual(code, 0, out)
        self.assertIn("[init] navegador para testes: não encontrado\n", out)

    def test_missing_program_is_named(self):
        folder = self.repo.parent / "vazia"
        folder.mkdir()
        (folder / "dirname").symlink_to(shutil.which("dirname"))
        self.assertEqual(self.init(PATH=str(folder)), (1, "[init] falta o programa git\n"))


if __name__ == "__main__":
    unittest.main()
