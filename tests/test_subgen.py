import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import subgen  # noqa: E402


class SrtTest(unittest.TestCase):
    def test_round_trip(self):
        rows = [{"start": 1.5, "end": 3.25, "text": "おはよう"},
                {"start": 3661.0, "end": 3662.004, "text": "二行目\nです"}]
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.ja.srt"
            subgen.write_srt(path, rows)
            self.assertEqual(subgen.parse_srt(path.read_text(encoding="utf-8")), rows)

    def test_vtt_style_dot_and_crlf(self):
        text = "1\r\n00:00:01.000 --> 00:00:02.500\r\nこんにちは\r\n\r\n"
        self.assertEqual(subgen.parse_srt(text), [{"start": 1.0, "end": 2.5, "text": "こんにちは"}])

    def test_block_without_text_is_skipped(self):
        self.assertEqual(subgen.parse_srt("1\n00:00:01,000 --> 00:00:02,000\n\n"), [])


class NameTest(unittest.TestCase):
    def test_clean_name_removes_characters_windows_forbids(self):
        cleaned = subgen.clean_name('a/b\\c:d*e?f"g<h>i|j')
        self.assertFalse(set('/\\:*?"<>|') & set(cleaned))

    def test_split_core_keeps_subtitle_tail(self):
        self.assertEqual(subgen.split_core("01 a.wav.ko.srt")[0], "01 a")

    def test_keeps_numbers(self):
        self.assertTrue(subgen.keeps_numbers("トラック01 その2", "트랙01 그 2"))
        self.assertFalse(subgen.keeps_numbers("トラック01", "트랙02"))

    def test_translated_titles_never_contain_path_separators(self):
        # 이름 번역 결과에 '/' 가 섞여도 파일·폴더 이름에 그대로 들어가지 않아야 한다
        original = subgen.translate_batch
        subgen.translate_batch = lambda items, opts, budget: {i["id"]: "본편/SE 없음" for i in items}
        try:
            with tempfile.TemporaryDirectory() as d:
                out = subgen.translate_titles(["本編/SEなし"], Path(d))
        finally:
            subgen.translate_batch = original
        self.assertEqual(len(out), 1)
        self.assertNotIn("/", next(iter(out.values())))


class VocalNoiseTest(unittest.TestCase):
    def test_drops_moans_breaths_and_laughs(self):
        for text in ["はぁ", "ハァ…♡", "- んっ、あっ", "ふふっ。", "あははっ、ふふっ。", "あんあん、あんあん。", "んー。"]:
            self.assertTrue(subgen.is_vocal_noise(text), text)

    def test_keeps_answers_questions_and_speech(self):
        for text in ["はい", "ええ。", "うんうんうん。", "ふーん", "あーあ", "えいっ", "んー？", "え?",
                     "しこしこ", "1、2", "はぁ、はぁって", "んっ、気持ちいい", ""]:
            self.assertFalse(subgen.is_vocal_noise(text), text)

    def test_drop_keeps_order_and_other_fields(self):
        blocks = [{"start": 0.0, "end": 1.0, "text": "まずは", "speaker": None},
                  {"start": 1.0, "end": 2.0, "text": "んっ、あっ", "speaker": None},
                  {"start": 2.0, "end": 3.0, "text": "準備です", "speaker": 1}]
        self.assertEqual(subgen.drop_vocal_noise(blocks), [blocks[0], blocks[2]])


if __name__ == "__main__":
    unittest.main()
