"""End to end: odd terminal types. Run: python3 -m unittest tests.e2e_terminals"""
from tests.terminal_driver import E2E


class TerminalTypes(E2E):
    def check(self, term):
        self.home.lockin("add", "First")
        self.home.lockin("add", "Second")
        b = self.open(term=term)
        raw = b.tmux("capture-pane", "-p", "-e", "-t", b.session)
        # the selected row: a grey background, or reverse video where there are no colours
        self.assertTrue(any("First" in ln and ("48;5;237" in ln or "\x1b[7m" in ln or "\x1b[44m" in ln)
                            for ln in raw.splitlines()), raw)
        b.keys("a", pause=0.3)
        b.type("Added")
        b.keys("Enter", pause=0.4)
        self.assertIn(("Added", 0), self.home.board())
        b.keys("q", pause=0.4)
        self.assertIn("EXITED 0", b.screen())
        self.assertNotIn("Traceback", b.errors())
        return b

    def test_without_colours(self):
        self.check("vt100")

    def test_one_that_cant_draw(self):
        self.check("dumb")

    def test_unknown(self):
        self.check("some-new-terminal")

    def test_not_set(self):
        self.check(None)

    def test_linux_console(self):
        self.check("linux")

    def test_it_says_when_it_switched(self):
        b = self.open(term="some-new-terminal")
        self.assertIn("some-new-terminal", b.screen())
