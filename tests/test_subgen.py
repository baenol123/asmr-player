import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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

    def test_number_only_line_is_dialogue(self):
        text = "1\n00:00:01,000 --> 00:00:02,000\n123\n\n2\n00:00:03,000 --> 00:00:04,000\nend\n"
        self.assertEqual([r["text"] for r in subgen.parse_srt(text)], ["123", "end"])

    def test_cues_without_blank_line(self):
        text = "1\n00:00:01,000 --> 00:00:02,000\n一つ目\n2\n00:00:03,000 --> 00:00:04,000\n二つ目\n"
        self.assertEqual(subgen.parse_srt(text), [{"start": 1.0, "end": 2.0, "text": "一つ目"},
                                                  {"start": 3.0, "end": 4.0, "text": "二つ目"}])

    def test_blank_line_between_time_and_text(self):
        text = "1\n00:00:01,000 --> 00:00:02,000\n\nこんにちは\n"
        self.assertEqual([r["text"] for r in subgen.parse_srt(text)], ["こんにちは"])


class RenameMapTest(unittest.TestCase):
    def test_chain_is_followed(self):
        self.assertEqual(subgen.follow_renames([("a.wav", "b.wav"), ("b.wav", "b.flac")]),
                         {"a.wav": "b.flac", "b.wav": "b.flac"})

    def test_undo_points_back_and_drops_same_place(self):
        moves = [("old.wav", "new.wav"), ("new.wav", "new.flac"), ("new.flac", "old.flac")]
        self.assertEqual(subgen.follow_renames(moves),
                         {"old.wav": "old.flac", "new.wav": "old.flac", "new.flac": "old.flac"})
        self.assertEqual(subgen.follow_renames([("a", "b"), ("b", "a")]), {"b": "a"})

    def test_rename_again_after_undo(self):
        self.assertEqual(subgen.follow_renames([("a", "b"), ("b", "a"), ("a", "b")]), {"a": "b"})


class FakeResponse:
    def __init__(self, status):
        self.status_code, self.text = status, "busy"


class ServerErrorTest(unittest.TestCase):
    def test_5xx_is_retried_briefly_then_raised_without_splitting(self):
        calls = []
        saved = subgen.requests.post, subgen.time.sleep, subgen.openai_key
        subgen.requests.post = lambda *a, **k: calls.append(1) or FakeResponse(503)
        subgen.time.sleep = lambda s: None
        subgen.openai_key = lambda: "test"
        try:
            batch = [{"id": i, "text": f"行{i}"} for i in range(20)]
            opts = {"source": "Japanese", "style": "", "glossary": {}, "preceding": [], "following": []}
            with patch.object(subgen, "TRANSLATORS", ()), self.assertRaises(subgen.ServerBusyError):
                subgen.translate_batch(batch, opts, {"left": subgen.SPLIT_BUDGET, "failed": 0})
        finally:
            subgen.requests.post, subgen.time.sleep, subgen.openai_key = saved
        self.assertEqual(len(calls), 3)


class SolTranslateTest(unittest.TestCase):
    def setUp(self):
        for name in ("sol", "neon"):
            subgen._engine_off.pop(name, None)
            self.addCleanup(subgen._engine_off.pop, name, None)
        # 이 컴퓨터에 agy 가 깔려 있어도 진짜 Neon 을 부르지 않게 Sol 만 둔다
        p = patch.object(subgen, "TRANSLATORS", ("sol",))
        p.start()
        self.addCleanup(p.stop)

    def test_sol_answer_is_used_without_api(self):
        with patch.object(subgen, "codex_exe", return_value="codex"), \
                patch.object(subgen, "sol_json", return_value={"translations": []}) as sol, \
                patch.object(subgen, "call_openai") as api:
            self.assertEqual(subgen.call_translator("p"), {"translations": []})
        sol.assert_called_once()
        api.assert_not_called()

    def test_failed_batch_goes_to_api_and_limit_pauses_sol(self):
        with patch.object(subgen, "codex_exe", return_value="codex"), \
                patch.object(subgen, "notify"), \
                patch.object(subgen, "call_openai", return_value={"translations": []}) as api:
            with patch.object(subgen, "sol_json", side_effect=subgen.RefusalError("no")):
                subgen.call_translator("p")
            self.assertTrue(subgen.engine_ready("sol"))   # 한 묶음 실패로는 멈추지 않는다
            with patch.object(subgen, "sol_json", side_effect=subgen.EngineUnavailable("usage limit")):
                subgen.call_translator("p")
            self.assertFalse(subgen.engine_ready("sol"))
            with patch.object(subgen, "sol_json") as sol:
                subgen.call_translator("p")
            sol.assert_not_called()
        self.assertEqual(api.call_count, 3)

    def test_refine_stays_on_api(self):
        with patch.object(subgen, "codex_exe", return_value="codex"), \
                patch.object(subgen, "sol_json") as sol, \
                patch.object(subgen, "call_openai", return_value={"translations": []}):
            opts = {"refine": True, "source": "Japanese", "glossary": {}, "preceding": [], "following": []}
            subgen.translate_batch([{"id": 0, "text": "はい"}], opts, {"left": 1, "failed": 0})
        sol.assert_not_called()

    def test_neon_takes_over_when_sol_is_out(self):
        with patch.object(subgen, "TRANSLATORS", ("sol", "neon")), \
                patch.object(subgen, "codex_exe", return_value="codex"), \
                patch.object(subgen, "agy_exe", return_value="agy"), \
                patch.object(subgen, "notify"), \
                patch.object(subgen, "sol_json", side_effect=subgen.EngineUnavailable("usage limit")), \
                patch.object(subgen, "neon_json", return_value={"translations": [1]}) as neon, \
                patch.object(subgen, "call_openai") as api:
            self.assertEqual(subgen.call_translator("p"), {"translations": [1]})
            self.assertEqual(subgen.translators(), ["neon"])   # Sol 은 한 시간 쉰다
            self.assertIn("agy", subgen.translator_label())
            neon.side_effect = subgen.RefusalError("no")
            subgen.call_translator("p")
        api.assert_called_once()   # Neon 도 못 하면 API

    def test_long_prompt_goes_through_a_file(self):
        import subprocess
        seen = {}

        def fake_run(args, **kw):
            seen["prompt"], seen["cwd"] = args[2], kw["cwd"]
            seen["file"] = Path(kw["cwd"], "request.txt").read_text(encoding="utf-8")
            out = json.dumps({"status": "SUCCESS", "response": '{"translations":[]}'})
            return subprocess.CompletedProcess(args, 0, out, "")
        with patch.object(subgen, "agy_exe", return_value="agy"), \
                patch.object(subgen.subprocess, "run", side_effect=fake_run):
            self.assertEqual(subgen.neon_json("あ" * 30000, {}), {"translations": []})
        self.assertIn("@request.txt", seen["prompt"])
        self.assertEqual(len(seen["file"]), 30000)


class OpusTranslateTest(unittest.TestCase):
    def run_opus(self, out, rc=0):
        import subprocess
        seen = {}

        def fake_run(args, **kw):
            seen.update(args=args, env=kw["env"], input=kw["input"])
            return subprocess.CompletedProcess(args, rc, json.dumps(out), "")
        with patch.object(subgen, "claude_exe", return_value="claude"), \
                patch.dict(subgen.os.environ, {"CLAUDECODE": "1", "ANTHROPIC_API_KEY": "x", "CLAUDE_CONFIG_DIR": "c"}), \
                patch.object(subgen.subprocess, "run", side_effect=fake_run):
            try:
                return subgen.opus_json("PROMPT", {"type": "object"})
            finally:
                self.seen = seen

    def test_structured_output_is_used_and_session_vars_are_dropped(self):
        got = self.run_opus({"is_error": False, "result": "{}", "structured_output": {"translations": [1]}})
        self.assertEqual(got, {"translations": [1]})
        args = self.seen["args"]
        self.assertEqual(args[args.index("--model") + 1], subgen.OPUS_MODEL)
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertEqual(self.seen["input"], "PROMPT")   # 지시문은 표준 입력으로
        env = self.seen["env"]
        self.assertNotIn("CLAUDECODE", env)              # 부른 Claude Code 세션에 붙지 않는다
        self.assertNotIn("ANTHROPIC_API_KEY", env)       # API 요금이 아니라 요금제로
        self.assertEqual(env.get("CLAUDE_CONFIG_DIR"), "c")

    def test_usage_limit_makes_engine_unavailable(self):
        with self.assertRaises(subgen.EngineUnavailable):
            self.run_opus({"is_error": True, "api_error_status": 429, "result": "Claude usage limit reached"})

    def test_text_answer_is_refusal(self):
        with self.assertRaises(subgen.RefusalError):
            self.run_opus({"is_error": False, "result": "I can't help with that."})

    def test_default_chain_is_sol_opus_neon(self):
        self.assertEqual(subgen.TRANSLATORS, ("sol", "opus", "neon"))
        with patch.object(subgen, "codex_exe", return_value=""), \
                patch.object(subgen, "claude_exe", return_value="claude"), \
                patch.object(subgen, "agy_exe", return_value="agy"), \
                patch.object(subgen, "opus_json", side_effect=RuntimeError("boom")), \
                patch.object(subgen, "neon_json", return_value={"translations": [2]}) as neon, \
                patch.object(subgen, "call_openai") as api:
            self.assertEqual(subgen.translators(), ["opus", "neon"])
            self.assertEqual(subgen.call_translator("p"), {"translations": [2]})   # Opus 가 못 하면 Neon
        neon.assert_called_once()
        api.assert_not_called()


class ChannelMergeTest(unittest.TestCase):
    """좌우를 나눠 받아쓸 때 양쪽에 겹쳐 잡힌 같은 말 (RJ01439098·RJ01601995 에서 나온 줄들)."""

    def levels(self, spans):
        import numpy as np
        lv = np.zeros((20 * 60, 2), np.float32)   # 1분, 0.05초 단위 dB
        for start, end, left, right in spans:
            lv[int(start * 20):int(end * 20)] = (left, right)
        return lv

    def line(self, start, end, text, speaker):
        return {"start": start, "end": end, "text": text, "speaker": speaker}

    def test_part_heard_on_the_other_side_folds_into_the_whole_line(self):
        lv = self.levels([(10, 13, 70, 45)])   # 왼쪽에서 말하고 오른쪽엔 새어 든 소리 — 일부만 잡혔다
        out = subgen.merge_channels([self.line(10.0, 13.0, "お前はマゾだからここで負けたい。", 0)],
                                    [self.line(10.1, 11.2, "お前はマゾだから。", 1)], lv)
        self.assertEqual([b["text"] for b in out], ["お前はマゾだからここで負けたい。"])

    def test_longer_line_is_kept_even_if_quieter(self):
        lv = self.levels([(10, 13, 45, 70)])
        out = subgen.merge_channels([self.line(10.0, 13.0, "あなたが抱く感情や劣情、", 0)],
                                    [self.line(10.0, 12.0, "あなたの抱く、", 1)], lv)
        self.assertEqual([b["text"] for b in out], ["あなたが抱く感情や劣情、"])

    def test_opposite_whispers_in_step_are_both_kept(self):
        # 두 사람이 같은 박자로 반대 말을 한다 — 소리로는 샌 소리처럼 보여도 다른 대사다
        lv = self.levels([(20, 23, 40, 70)])
        for left, right in [("漏らすな、漏らすな。", "漏らせ、漏らせ。"), ("負けるな。", "負けろ。"),
                            ("十、漏らすな。", "五、漏らすな。"), ("いいんですよ", "いいのよ")]:
            out = subgen.merge_channels([self.line(20.0, 21.5, left, 0)], [self.line(20.1, 21.4, right, 1)], lv)
            self.assertEqual(len(out), 2, left)

    def test_line_heard_wrong_on_the_other_side_stays(self):
        # 새어 든 쪽이 말을 잘못 들어 다르면 두 줄을 남긴다 — 다른 대사를 빼는 것보다 낫다
        lv = self.levels([(10, 13, 70, 45)])
        out = subgen.merge_channels([self.line(10.0, 13.0, "両方のお耳をねちっこくしゃぶられながら、", 0)],
                                    [self.line(10.1, 13.2, "両方のお耳をべっちょりとしゃぶられながら、", 1)], lv)
        self.assertEqual(len(out), 2)

    def test_centered_voice_with_kana_difference_is_one_line(self):
        lv = self.levels([(5, 7, 60, 60)])
        out = subgen.merge_channels([self.line(5.0, 6.5, "最低のちんぽです。", 0)],
                                    [self.line(5.0, 6.6, "最低のチンポです。", 1)], lv)
        self.assertEqual(len(out), 1)

    def test_two_voices_each_loud_in_own_ear_are_both_kept(self):
        lv = self.levels([(5.0, 5.5, 70, 40), (5.5, 6.0, 40, 70)])
        out = subgen.merge_channels([self.line(5.0, 5.5, "右のお耳も舐めてあげますね", 0)],
                                    [self.line(5.5, 6.0, "左のお耳も舐めちゃうわよ", 1)], lv)
        self.assertEqual(len(out), 2)

    def test_sequential_replies_in_each_ear_are_kept(self):
        lv = self.levels([(30, 31, 40, 70), (31.2, 32, 70, 40)])
        out = subgen.merge_channels([self.line(31.2, 32.0, "はい。", 0)], [self.line(30.0, 31.0, "はい。", 1)], lv)
        self.assertEqual(len(out), 2)

    def test_unpaired_leak_moves_to_the_loud_side(self):
        lv = self.levels([(20, 22, 40, 70)])
        out = subgen.merge_channels([self.line(20.0, 22.0, "知りませんよ", 0)], [], lv)
        self.assertEqual(out[0]["speaker"], 1)

    def test_same_speaker_overlapping_twice_is_one_line(self):
        out = subgen.merge_channels([self.line(53.5, 56.7, "もうとっくにだめになってしまっているのでしょうか。", 0),
                                     self.line(55.2, 58.5, "もうとっくにダメになってしまっているのでしょうか", 0),
                                     self.line(59.0, 60.0, "はい", 0), self.line(60.1, 61.0, "はい", 0)], [], None)
        # 겹친 같은 말은 하나로, 잇달아 한 같은 말은 그대로
        self.assertEqual([b["text"] for b in out], ["もうとっくにだめになってしまっているのでしょうか。", "はい", "はい"])

    def test_without_levels_same_lines_still_merge(self):
        out = subgen.merge_channels([self.line(1.0, 2.0, "最低のちんぽです", 0)],
                                    [self.line(1.0, 2.0, "最低のチンポです", 1),
                                     self.line(4.0, 5.0, "泣き虫なおちんちん", 1)], None)
        self.assertEqual(len(out), 2)


class RefinePromptTest(unittest.TestCase):
    def test_speaker_dash_follows_the_source_line(self):
        self.assertEqual(subgen.keep_dash("- 最低のチンポです", "最低のチンポです。"), "- 最低のチンポです。")
        self.assertEqual(subgen.keep_dash("はい", "- 네"), "네")
        self.assertEqual(subgen.keep_dash("- はい", "-네"), "- 네")

    def test_refine_gets_source_terms_only(self):
        opts = {"source": "Japanese", "glossary": {"チンポ": "자지"}, "preceding": [], "following": []}
        prompt = subgen.build_refine_prompt([{"id": 0, "text": "チンポ"}], opts)
        self.assertIn("- チンポ", prompt)
        self.assertNotIn("자지", prompt)   # 일본어 교정에 번역어를 주면 일본어 줄에 한국어를 써 넣는다


class WatchTest(unittest.TestCase):
    def test_empty_audio_is_not_marked_tried(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "w").mkdir()
            (root / "w" / "a.wav").write_bytes(b"")
            track = {"path": "w/a.wav", "srt": None, "srtLang": None}
            saved = subgen.make_subtitle
            subgen.make_subtitle = lambda *a: self.fail("빈 파일을 받아쓰면 안 된다")
            try:
                tried = set()
                subgen.process_work(root / "w", root, lambda f: ([track],), lambda b: b.decode(), tried)
            finally:
                subgen.make_subtitle = saved
            self.assertEqual(tried, set())


def has_ffmpeg():
    import shutil
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class ChunkTest(unittest.TestCase):
    @unittest.skipUnless(has_ffmpeg(), "ffmpeg 없음")
    def test_tiny_last_chunk_is_dropped(self):
        import subprocess
        saved = subgen.CHUNK_SECONDS
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / "a.wav"
            # 2.3초짜리를 1초 단위로 자르면 0.3초 끝 조각이 생긴다
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=2.3", str(audio)],
                           check=True)
            out = Path(d) / "out"
            out.mkdir()
            try:
                subgen.CHUNK_SECONDS = 1
                chunks = subgen.extract_chunks(audio, out, direct=False)
            finally:
                subgen.CHUNK_SECONDS = saved
        self.assertEqual([start for _, start in chunks], [0, 1])


class AstraCallTest(unittest.TestCase):
    def test_quiet_args_keep_audio_server(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            Path(d, "config.toml").write_text(
                '[mcp_servers.node_repl]\ncommand = "x"\n[mcp_servers.node_repl.env]\nA = "1"\n'
                '[mcp_servers.notion]\nurl = "https://x"\n[mcp_servers.docs-2]\nurl = "https://y"\n', encoding="utf-8")
            with patch.dict(subgen.os.environ, {"CODEX_HOME": d}):
                args = subgen.codex_quiet_args()
        self.assertEqual(args, ["-c", "notify=[]", "-c", "mcp_servers.notion.enabled=false",
                                "-c", "mcp_servers.docs-2.enabled=false"])

    def test_crash_is_retried_once(self):
        import subprocess
        from unittest.mock import patch
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            if len(calls) == 2:
                Path(args[args.index("-o") + 1]).write_text(
                    '{"lines":[{"start":0,"end":1,"text":"はい"}]}', encoding="utf-8")
                return subprocess.CompletedProcess(args, 0, "", "")
            return subprocess.CompletedProcess(args, 3221226505, "", "ERROR rmcp::transport::worker: worker quit")
        with tempfile.TemporaryDirectory() as d:
            clip = Path(d) / "a.mp3"
            clip.write_bytes(b"x")
            with patch.object(subgen, "codex_exe", return_value="codex"), \
                    patch.object(subgen, "audio_seconds", return_value=5), \
                    patch.object(subgen.subprocess, "run", side_effect=fake_run):
                blocks = subgen.astra_chunk(clip, 0)
                self.assertEqual([b["text"] for b in blocks], ["はい"])
                # 두 번 다 죽으면 MAI 로 넘어가도록 오류를 올린다
                with patch.object(subgen.subprocess, "run",
                                  return_value=subprocess.CompletedProcess([], 3221226505, "", "")) as run:
                    with self.assertRaises(RuntimeError):
                        subgen.astra_chunk(clip, 0)
                self.assertEqual(run.call_count, 2)


class NeonCallTest(unittest.TestCase):
    def run_neon(self, stdout, rc=0):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            clip = Path(d) / "ch0_001.mp3"
            clip.write_bytes(b"x")
            with patch.object(subgen, "agy_exe", return_value="agy"), \
                    patch.object(subgen, "audio_seconds", return_value=600), \
                    patch.object(subgen.subprocess, "run",
                                 return_value=subprocess.CompletedProcess([], rc, stdout, "")) as run:
                blocks = subgen.neon_chunk(clip, 600, ["シスター"])
            args, kwargs = run.call_args
            self.assertEqual(kwargs["cwd"], d)   # @이름 으로 붙이므로 그 폴더에서 실행한다
            self.assertIn("@ch0_001.mp3", args[0][2])
            self.assertIn("シスター", args[0][2])
        return blocks

    def test_lines_are_offset_and_shifted(self):
        out = json.dumps({"status": "SUCCESS", "response": '```json\n{"lines":[{"start":1.0,"end":2.0,"text":"はい"}]}\n```'})
        blocks = self.run_neon(out)
        self.assertEqual([(b["start"], b["end"], b["text"]) for b in blocks],
                         [(601.0 + subgen.NEON_SHIFT, 602.0 + subgen.NEON_SHIFT, "はい")])

    def test_quota_error_makes_engine_unavailable(self):
        out = json.dumps({"status": "ERROR", "response": "Weekly limit exhausted. Resets in 3 days."})
        with self.assertRaises(subgen.EngineUnavailable):
            self.run_neon(out, rc=1)

    def test_text_refusal_is_refusal_not_unavailable(self):
        out = json.dumps({"status": "SUCCESS", "response": "I can't transcribe this due to content limits."})
        with self.assertRaises(subgen.RefusalError):
            self.run_neon(out)

    def test_default_order_puts_neon_first(self):
        with tempfile.TemporaryDirectory() as d, patch.object(subgen, "BASE", Path(d)):
            self.assertEqual(subgen.engine_order(), ["neon", "astra", "mai"])


class FlacTest(unittest.TestCase):
    def write_wav(self, path, bits):
        import random
        import wave
        rnd = random.Random(bits)
        top = 2 ** (bits - 1) - 1
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(bits // 8)
            w.setframerate(44100)
            w.writeframes(b"".join((rnd.randint(-top // 4, top // 4) | 1).to_bytes(bits // 8, "little", signed=True)
                                   for _ in range(4410)))

    @unittest.skipUnless(has_ffmpeg(), "ffmpeg 없음")
    def test_lowest_bit_difference_is_caught(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            for bits, same in ((16, True), (24, True), (32, False)):
                wav, flac = Path(d) / f"{bits}.wav", Path(d) / f"{bits}.flac"
                self.write_wav(wav, bits)
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(wav), "-c:a", "flac", str(flac)],
                               check=True)
                self.assertEqual(subgen._same_audio(wav, flac), same, bits)

    @unittest.skipUnless(has_ffmpeg(), "ffmpeg 없음")
    def test_only_16_and_24_bit_are_candidates(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder = root / "w"
            folder.mkdir()
            tracks = []
            for bits in (16, 24, 32):
                self.write_wav(folder / f"{bits}.wav", bits)
                tracks.append({"path": f"w/{bits}.wav", "srt": None, "srtLang": "ko"})
            scan = lambda f: (tracks,)
            saved = subgen.FLAC_AFTER_DAYS
            try:
                subgen.FLAC_AFTER_DAYS = 10**6   # 아직 바꿀 때가 아니면 None — 나중에 다시 본다
                self.assertIsNone(subgen.flac_candidates(folder, root, scan, set()))
                subgen.FLAC_AFTER_DAYS = 0
                got = subgen.flac_candidates(folder, root, scan, set())
            finally:
                subgen.FLAC_AFTER_DAYS = saved
            self.assertEqual(sorted(os.path.basename(p) for p in got), ["16.wav", "24.wav"])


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

    def test_drops_chant_only_lines(self):
        for text in ["しこしこしこしこ", "- シコシコシコシコ。", "しこっ、しこっ", "シコシコッ♪", "しこ"]:
            self.assertTrue(subgen.is_chant(text), text)
        for text in ["しこしこ、もっと速く", "シコシコという声を聞くだけで", "はい", ""]:
            self.assertFalse(subgen.is_chant(text), text)
        blocks = [{"start": 0.0, "end": 1.0, "text": "しこしこしこ", "speaker": 0},
                  {"start": 1.0, "end": 2.0, "text": "しこしこ、もっと速く", "speaker": 1}]
        self.assertEqual(subgen.drop_vocal_noise(blocks), [blocks[1]])


if __name__ == "__main__":
    unittest.main()
