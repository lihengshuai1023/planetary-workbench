"""Paper layout contracts, independent of the installed Chinese font."""
import unittest
from unittest.mock import patch

from planetary_workbench import delivery_pdf, delivery_present


class Canvas:
    def __init__(self):
        self.pages = [[]]

    def text(self, x, y, text, *args):
        self.pages[-1].append((y, text))

    def measure(self, text, size):
        return size * len(text)

    def box(self, *args):
        pass

    def end_page(self):
        self.pages.append([])


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.canvas = Canvas()
        with patch.object(delivery_present, "facts", return_value={"meta": "test"}):
            self.page = delivery_pdf.Layout(None, {}, self.canvas)
        self.page.start()

    def test_percentages_and_words_wrap_as_units(self):
        for token in ["94.21%", "1,737,400", "20.3°", "ShadowCam", "−5.49"]:
            text = "有效覆盖达到" + token + "，待检"
            lines = self.page.wrap(text, (len(token)+2)*9, 9)
            self.assertEqual("".join(lines), text)
            self.assertTrue(any(token in s for s in lines), lines)
            self.assertTrue(all(not s.startswith("，") for s in lines))
        long_id = "01234567ab"*7
        spans = self.page.wrap(long_id, 65, 9)
        self.assertEqual("".join(spans), long_id)
        self.assertTrue(all(len(item)<=7 for item in spans))

    def test_keep_short_table_with_note_and_repeat_heading_on_long_tables(self):
        self.page.y = 624
        self.page.section(delivery_present.section("光照", ["影像"], [[str(i)] for i in range(5)],
                                                   [1], "按投影范围统计"))
        self.assertEqual(len(self.canvas.pages), 2)
        self.assertNotIn("光照", dict(self.canvas.pages[0]).values())
        self.assertIn("按投影范围统计", dict(self.canvas.pages[1]).values())
        self.page.section(delivery_present.section("履历", ["步骤"], [[f"步骤 {i}"] for i in range(72)],
                                                   [1], "仅用于复算"))
        self.assertGreater(len(self.canvas.pages), 3)
        self.assertIn("步骤 70", dict(self.canvas.pages[-1]).values())
        self.assertIn("步骤 71", dict(self.canvas.pages[-1]).values())
        self.assertIn("仅用于复算", dict(self.canvas.pages[-1]).values())
        for page in self.canvas.pages[2:]:
            self.assertIn("履历 · 续", dict(page).values())
            self.assertIn("步骤", dict(page).values())
