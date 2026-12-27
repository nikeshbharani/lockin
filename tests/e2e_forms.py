"""End to end: typing in the add and edit forms. Run: python3 -m unittest tests.e2e_forms"""
import unicodedata

from tests.terminal_driver import E2E

LONG = "".join(f"{i:02}abcdefgh" for i in range(12))  # 120 letters, longer than the box


def columns(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


class Selecting(E2E):
    def setUp(self):
        super().setUp()
        self.home.lockin("add", "one two three")
        self.b = self.open()

    def edit(self, *keys, text=None):
        self.b.keys("g", "e", pause=0.2)
        self.b.keys(*keys)
        if text is not None:
            self.b.type(text)
        self.b.keys("Enter", pause=0.4)
        return self.home.board()[0][0]

    def test_shift_arrows_select_and_typing_replaces(self):
        self.assertEqual(self.edit(*["S-Left"] * 5, text="3"), "one two 3")

    def test_shift_home_and_backspace(self):
        self.assertEqual(self.edit("S-Home", "BSpace", text="new"), "new")

    def test_shift_right_and_delete(self):
        self.assertEqual(self.edit("Home", "S-Right", "S-Right", "S-Right", "S-Right", "DC"), "two three")

    def test_an_arrow_drops_the_selection(self):
        self.assertEqual(self.edit("Home", "S-End", "Left", text="X"), "Xone two three")

    def test_mouse_off_leaves_it_to_the_terminal(self):
        self.b.keys("q", pause=0.3)
        self.assertIn("The mouse is off", self.home.lockin("mouse", "off").stdout)
        self.b = self.open()
        self.b.keys("e", pause=0.3)  # a form open, and the board: LockIN doesn't take the mouse
        self.assertEqual(self.b.tmux("display", "-p", "-t", self.b.session, "#{mouse_any_flag}").strip(), "0")
        self.assertIn("The mouse is on", self.home.lockin("mouse", "on").stdout)


class LongTitles(E2E):
    def setUp(self):
        super().setUp()
        self.home.lockin("add", LONG)
        self.b = self.open(cols=80)
        self.b.keys("g", "e", "Home", pause=0.3)
        self.left = self.b.cursor()[0]

    def box(self):
        x, y = self.b.cursor()
        return self.b.screen().splitlines()[y][self.left:].rstrip(" │"), x - self.left

    def test_selecting_from_the_end_moves_the_cursor_not_the_text(self):
        self.b.keys("End")
        shown, at = self.box()
        self.b.keys(*["S-Left"] * 10, pause=0.05)
        self.assertEqual(self.box(), (shown, at - 10))

    def test_the_text_only_slides_at_the_sides(self):
        width = len(self.box()[0])  # (the title fills the box)
        self.b.keys(*["S-Right"] * (width - 1), pause=0.03)
        shown, at = self.box()
        self.assertTrue(LONG.startswith(shown) and at == width - 1, (shown, at))
        self.b.keys("S-Right", pause=0.1)
        self.assertEqual(self.box()[1], width - 1)
        self.assertNotEqual(self.box()[0], shown)


class WideLetters(E2E):
    """Chinese, Japanese and Korean letters and most emoji take two columns."""

    def setUp(self):
        super().setUp()
        self.b = self.open()
        self.b.keys("a", pause=0.3)
        self.start = self.b.cursor()[0]

    def test_the_cursor_follows_the_text(self):
        for text in ("日本語", "中文标题", "한국어", "Café ☕ 日本", "🎉 party"):
            self.b.type(text)
            self.assertEqual(self.b.cursor()[0] - self.start, columns(text), text)
            self.b.keys("C-u")

    def test_moving_and_replacing_over_wide_letters(self):
        self.b.type("日本語テスト")
        self.b.keys("Left", "Left")
        self.assertEqual(self.b.cursor()[0] - self.start, columns("日本語テ"))
        self.b.keys("S-Left", "S-Left")
        self.b.type("X")
        self.b.keys("Enter", pause=0.4)
        self.assertEqual(self.home.board(), [("日本Xスト", 0)])

    def test_a_long_title_stays_inside_the_form(self):
        self.b.type("日本語中文" * 12)
        line = self.b.screen().splitlines()[self.b.cursor()[1]]
        self.assertTrue(line.rstrip().endswith("│"), line)


class TinyWindows(E2E):
    def test_the_form_waits_for_a_bigger_window(self):
        b = self.open()
        b.keys("a", pause=0.3)
        b.type("Half")
        b.resize(3, 10)
        b.type("zz")  # can't be seen, so it isn't typed
        b.keys("Enter", pause=0.3)
        self.assertEqual(self.home.board(), [])
        b.resize(19, 10)
        self.assertIn("bigger", b.screen())
        b.resize(90, 24)
        self.assertIn("Half", b.screen())
        b.type("way")
        b.keys("Enter", pause=0.4)
        self.assertEqual(self.home.board(), [("Halfway", 0)])
        self.assertHealthy(b)

    def test_every_pop_up_at_tiny_sizes(self):
        self.home.lockin("add", "A task")
        b = self.open()
        for keys in (["a"], ["g", "e"], ["2", "a"], ["1", "g", "BSpace"], ["?"], ["1", "h"]):
            for cols, rows in ((3, 10), (1, 1), (5, 1), (20, 3), (90, 2)):
                b.resize(90, 24)
                b.keys("Escape", "Escape", "Escape", "1", pause=0.06)
                b.resize(cols, rows)
                b.keys(*keys, "x", "Left", "Down", "Tab", pause=0.05)
                self.assertNotIn("Traceback", b.errors(), (keys, cols, rows))
        b.resize(90, 24)
        self.assertHealthy(b)
