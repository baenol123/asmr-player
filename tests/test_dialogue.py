"""외부 요청 없이 음성 힌트, 대조, 문맥과 검수의 경계를 확인한다."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import subgen as sg
import speech
import dialogue


def cue(text="こんにちは", start=1, **kw):
    return dict(text=text, start=start, end=start + 1, speaker=None, **kw)


def response(*pairs):
    return {"translations": [{"id": i, "translation": t} for i, t in pairs]}


class SpeechTest(unittest.TestCase):
    def test_only_known_observations_propagate(self):
        self.assertEqual(speech.hints({"emotion": "playful", "delivery": "whisper", "channel": "R"}),
                         {"emotion": "playful", "delivery": "whisper"})
        self.assertEqual(speech.hints({"emotion": ["angry"], "delivery": "unknown"}), {})

    def test_kana_and_word_equivalence(self):
        self.assertEqual(speech.reading("ありがとう！"), speech.reading("アリガトウ"))
        if speech.has_dictionary():
            self.assertEqual(speech.reading("気持ちいい"), speech.reading("きもちいい"))

    def test_phonetic_and_time_agreement(self):
        good = speech.compare(cue("ありがとう"), [cue("アリガトウ")])
        bad = speech.compare(cue("ありがとう"), [cue("また来週")])
        self.assertGreaterEqual(good["score"], 85)
        self.assertLess(bad["score"], 60)
        self.assertNotIn("score", speech.compare(cue(), []))

    def test_chunk_seam_and_real_repeats(self):
        chunks = [[cue("おはよう", 599), cue("はい", 601)],
                  [cue("おはよう", 599.1), cue("はい", 601.1), cue("はい", 602.5)]]
        self.assertEqual([x["text"] for x in speech.stitch(chunks)], ["おはよう", "はい", "はい"])
        # MAI 도 같은 시각에 들은 반복만 살린다. 배경음만으로는 근거가 되지 않는다
        heard = [cue("まだです", t, score=90) for t in (1, 3, 5, 7)]
        self.assertEqual(sg.filter_hallucinations(heard), heard)
        self.assertEqual(len(sg.filter_hallucinations([cue("まだです", t) for t in (1, 3, 5, 7)])), 2)

    def test_bleed_fragment_from_other_channel_is_merged(self):
        # 반대쪽 채널로 새어 든 소리의 조각은 화자가 달라도 한 줄로 합친다
        turns = [dict(cue("はい、分かりました"), speaker=0), dict(cue("分かりました", 1.1), speaker=1)]
        self.assertEqual(len(sg.tidy_timing(turns)), 1)


class TranslationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        for p in (patch.object(sg, "BASE", self.folder),
                  patch("requests.sessions.Session.request", side_effect=AssertionError("network"))):
            p.start()
            self.addCleanup(p.stop)

    def test_prosody_survives_restart_but_does_not_leak_into_srt(self):
        audio = self.folder / "a.mp3"
        rows = sg.blocks_to_rows([cue(emotion="playful", delivery="whisper")])
        dialogue.save_hints(audio, rows)
        src = audio.with_suffix(".ja.srt")
        sg.write_srt(src, rows)
        self.assertNotIn("whisper", src.read_text("utf-8"))
        plain = sg.parse_srt(src.read_text("utf-8"))
        self.assertEqual(dialogue.restore_hints(audio, plain)[0]["delivery"], "whisper")
        plain[0]["text"] = "違う"
        self.assertNotIn("delivery", dialogue.restore_hints(audio, plain)[0])

    def test_memory_and_emotion_enter_prompt(self):
        rows = [cue("こんにちは", i, emotion="playful") for i in range(21)]
        with patch.object(sg, "call_openai", side_effect=[
                response(*[(i, "안녕") for i in range(20)]), response((20, "안녕"))]) as api:
            out, failed = sg.translate_rows(rows, self.folder, "Japanese", mode="economy")
        self.assertEqual(failed, 0)
        self.assertIn("playful", api.call_args_list[0].args[0])
        self.assertIn("안녕", api.call_args_list[1].args[0])
        self.assertEqual(out[-1]["start"], 20)

    def test_review_edits_only_selected_ids(self):
        rows = [cue("はい"), cue("123", 2)]
        with patch.object(sg, "call_openai", side_effect=[
                response((0, "네"), (1, "12")), response((0, "변경 금지"), (1, "123"), (8, "가짜"))]):
            out, failed = sg.translate_rows(rows, self.folder, "Japanese", mode="standard")
        self.assertEqual([r["text"] for r in out], ["네", "123"])
        self.assertEqual(failed, 0)

    def test_explicit_engine_selection_wins(self):
        (self.folder / "받아쓰기엔진.txt").write_text("elevenlabs", encoding="utf-8")
        self.assertEqual(sg.engine_order(self.folder, mode="economy"), ["elevenlabs"])

    def test_work_guide_and_review_resume_after_network_failure(self):
        work = self.folder / "W"
        work.mkdir()
        for i, text in enumerate(("おはよう", "ありがとう")):
            (work / f"{i}.mp3").write_bytes(b"test")
            sg.write_srt(work / f"{i}.ja.srt", [cue(text)])
        (work / sg.QUALITY_FILE).write_text("best", encoding="utf-8")

        def scan(folder):
            return ([{"path": f"W/{i}.mp3", "srt": f"W/{i}.ja.srt", "srtLang": "ja"} for i in range(2)],)

        info = {k: "선후배" for k in dialogue.PROFILE_FIELDS}
        tried = set()
        outputs = [info, response((0, "안녕하세요")), response(), response((0, "고마워요")),
                   sg.ServerBusyError("offline")]
        with patch.object(sg, "call_openai", side_effect=outputs) as api, patch.object(sg, "notify"):
            pause = sg.process_work(work, self.folder, scan, bytes.decode, tried)
            self.assertEqual(pause, sg.PAUSE_ON_NETWORK_ERROR)
            self.assertIn("ありがとう", api.call_args_list[0].args[0])
            self.assertIn("선후배", api.call_args_list[1].args[0])
            self.assertIn("안녕하세요", api.call_args_list[3].args[0])
            self.assertEqual(tried, {"W/0.mp3"})
        with patch.object(sg, "call_openai", return_value=response((0, "감사해요"))) as api:
            self.assertEqual(sg.process_work(work, self.folder, scan, bytes.decode, set()), 0)
            self.assertEqual(api.call_count, 1)
            self.assertIn("Independently check", api.call_args.args[0])
        self.assertIn("감사해요", (work / "1.ko.srt").read_text("utf-8"))
        self.assertFalse(list((self.folder / "cache/dialogue").glob("*.progress.json")))

    def test_astra_to_srt_to_translation(self):
        audio = self.folder / "a.wav"
        audio.touch()
        def fake_run(args, **kwargs):
            dest = Path(args[args.index("-o") + 1])
            self.assertIn("delivery", args[-1])
            dest.write_text(json.dumps({"lines": [dict(cue(), emotion="warm", delivery="soft"),
                                                   None, cue("test", 30)]}), encoding="utf-8")
            return None
        with patch.object(sg, "codex_exe", return_value="fake"), patch.object(sg, "audio_seconds", return_value=4), \
                patch.object(sg.subprocess, "run", side_effect=fake_run):
            blocks = sg.astra_chunk(audio, 0)
        self.assertEqual(len(blocks), 1)
        with patch.object(sg, "stereo_split_on", return_value=(False, "")), \
                patch.object(sg, "transcribe", return_value=sg.blocks_to_rows(blocks)), \
                patch.object(sg, "call_openai", return_value=response((0, "こんにちは！"))):
            sg.prepare_subtitle(audio, None, "Japanese", self.folder, bytes.decode, "standard")
        rows, lang, _ = sg.prepare_subtitle(audio, audio.with_suffix(".ja.srt"), "Japanese",
                                           self.folder, bytes.decode, "standard")
        with patch.object(sg, "call_openai", return_value=response((0, "안녕하세요"))) as api:
            out, _ = sg.translate_rows(rows, self.folder, lang)
        payload = json.loads(api.call_args.args[0].split("Input blocks as JSON:\n")[-1])
        self.assertEqual(payload[0]["delivery"], "soft")
        self.assertEqual(payload[0]["emotion"], "warm")
        self.assertEqual(out[0]["text"], "안녕하세요")

    def test_edit_examples_require_baseline_and_unchanged_times(self):
        audio = self.folder / "a.wav"
        src, ko = [cue()], [cue("안녕")]
        sg.write_srt(audio.with_suffix(".ja.srt"), src)
        target = audio.with_suffix(".ko.srt")
        sg.write_srt(target, [cue("안녕하세요")])
        dialogue.save_hints(audio, src)
        self.assertFalse(dialogue.edited_examples(audio, sg.parse_srt))
        dialogue.save_hints(audio, src, ko)
        examples = dialogue.edited_examples(audio, sg.parse_srt)
        self.assertEqual(examples, [["こんにちは", "안녕하세요"]])
        self.assertEqual(dialogue.relevant(examples, src), examples)
        self.assertFalse(dialogue.relevant(examples, [cue("全然違う")]))
        sg.write_srt(target, [cue("안녕하세요", 3)])
        self.assertFalse(dialogue.edited_examples(audio, sg.parse_srt))

    def test_guide_cache_and_edits(self):
        guide = {k: "test" for k in dialogue.PROFILE_FIELDS}
        track = [[cue("こんにちは" * 1700)]]
        with patch.object(sg, "call_openai", return_value=guide) as api:
            for _ in range(2):
                self.assertEqual(dialogue.guide(track, self.folder, "model", api), guide)
            self.assertEqual(api.call_count, 2)
            self.assertIn("test", api.call_args.args[0])
        with self.assertRaises(ValueError):
            dialogue.guide([[cue("new")]], self.folder, "model", lambda *a, **k: {})

    def test_quality_and_privacy_settings(self):
        self.assertEqual(sg.quality(), "standard")
        self.assertFalse(sg.use_edits())
        sg.save_settings(dict(style="", glossary="", corrections="", quality="economy", learn=True))
        self.assertEqual(sg.engine_order(), ["mai", "astra"])
        self.assertTrue(sg.load_settings()["learn"])
        work = self.folder / "work"
        work.mkdir()
        (work / sg.QUALITY_FILE).write_text("best", encoding="utf-8")
        self.assertEqual(sg.engine_order(work), ["astra", "mai"])
        sg.save_settings(dict(style="", glossary="", corrections=""))
        self.assertEqual(sg.quality(), "economy")

    def test_review_failure_preserves_initial_translation(self):
        notes = []
        with patch.object(sg, "call_openai", side_effect=[response((0, "안녕")), sg.RefusalError()]):
            out, _ = sg.translate_rows([cue()], self.folder, "Japanese", mode="best", notes=notes)
        self.assertEqual(out[0]["text"], "안녕")
        self.assertTrue(notes)

    def test_review_http_error_keeps_initial_translation(self):
        notes = []
        with patch.object(sg, "call_openai", side_effect=[response((0, "안녕")), sg.requests.HTTPError("408")]):
            out, _ = sg.translate_rows([cue()], self.folder, "Japanese", mode="best", notes=notes)
        self.assertEqual(out[0]["text"], "안녕")
        self.assertTrue(notes)

    def test_guide_http_error_still_translates(self):
        work = self.folder / "test"
        work.mkdir()
        audio = work / "a.mp3"
        audio.write_bytes(b"test")
        track = dict(path="test/a.mp3", srtLang="ja", srt="test/a.ja.srt")
        sg.write_srt(audio.with_suffix(".ja.srt"), [cue()])
        with patch.object(sg, "call_openai", side_effect=[sg.requests.HTTPError("422"), response((0, "안녕"))]), \
                patch.object(sg, "notify"):
            self.assertEqual(sg.process_work(work, self.folder, lambda f: ([track],), bytes.decode, set()), 0)
        self.assertTrue(audio.with_suffix(".ko.srt").exists())

    def test_pause_while_transcribing_still_translates_ready_tracks(self):
        # 두 번째 트랙에서 Astra 한도에 걸려도 받아쓰기를 마친 첫 트랙은 번역까지 끝낸다
        work = self.folder / "W"
        work.mkdir()
        for i in range(2):
            (work / f"{i}.mp3").write_bytes(b"test")
        sg.write_srt(work / "0.ja.srt", [cue("おはよう")])
        tracks = [dict(path="W/0.mp3", srtLang="ja", srt="W/0.ja.srt"), dict(path="W/1.mp3", srtLang=None, srt=None)]
        info = {k: "선후배" for k in dialogue.PROFILE_FIELDS}
        tried = set()
        with patch.object(sg, "call_openai", side_effect=[info, response((0, "안녕"))]), \
                patch.object(sg, "stereo_split_on", return_value=(False, "")), \
                patch.object(sg, "transcribe", side_effect=sg.FatalApiError("usage limit")), \
                patch.object(sg, "notify"):
            pause = sg.process_work(work, self.folder, lambda f: (tracks,), bytes.decode, tried)
        self.assertEqual(pause, sg.PAUSE_ON_API_ERROR)
        self.assertTrue((work / "0.ko.srt").exists())
        self.assertEqual(tried, {"W/0.mp3"})

    def test_rescore_accepts_only_better_alignment_within_limit(self):
        rows = speech.corroborate([cue("全然違う", i) for i in (2, 7)], [cue("おはよう", i) for i in (2, 7)])
        with patch.object(sg, "engine_ready", return_value=True), patch.object(sg, "clip_audio") as clip, \
                patch.object(sg, "astra_chunk", return_value=[cue("おはよう", 2, emotion="warm")]):
            self.assertEqual(sg.recheck_speech(rows, None, self.folder, 1, [], 1, []), 1)
            self.assertEqual(clip.call_args.args[-1], 1)
            self.assertEqual(rows[0]["emotion"], "warm")
            self.assertEqual(rows[0]["text"], "おはよう")
            self.assertEqual(rows[1]["text"], "全然違う")
        with patch.object(sg, "engine_ready", return_value=True), patch.object(sg, "clip_audio"), \
                patch.object(sg, "astra_chunk", return_value=[cue("違います", 7)]):
            sg.recheck_speech(rows, None, self.folder, 1, [], 1, [])
            self.assertEqual(rows[1]["text"], "全然違う")

    @unittest.skipUnless(sg.shutil.which("ffmpeg") and sg.shutil.which("ffprobe"), "ffmpeg 필요")
    def test_real_overlapping_chunks(self):
        import wave
        p = self.folder / "test.wav"
        with wave.open(str(p), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", ""))
            wav.writeframes(b"\0\0" * 8000 * 19)
        with patch.object(sg, "CHUNK_SECONDS", 10):
            chunks = sg.extract_chunks(p, self.folder, direct=False)
        self.assertEqual([offset for _, offset in chunks], [0, 7])
        self.assertAlmostEqual(sg.audio_seconds(chunks[0][0]), 13, delta=.2)
        self.assertAlmostEqual(sg.audio_seconds(chunks[1][0]), 12, delta=.2)

    def test_review_bad_response_is_not_dialogue(self):
        opts = {"style": "", "glossary": {}, "source": "Japanese"}
        items = [dict(id=0, text="大丈夫？")]
        for val in (None, {}, {"translations": "error"}):
            with self.assertRaises(ValueError):
                dialogue.review(items, {0: "괜찮아?"}, opts, "best", lambda prompt: val)
        edits = dialogue.review(items, {0: "괜찮아?"}, opts, "best",
                                lambda prompt: response((0, ""), (True, "oops"), (0, "-->")))
        self.assertFalse(edits)

    def test_dual_pass_keeps_stereo_hints_and_mai_fallback(self):
        audio = self.folder / "test.mp3"
        def mai(path, offset):
            return [cue("おはよう" if path == "L" else "こんにちは")], []

        def astra(path, *args):
            if path == "R":
                raise sg.RefusalError("unavailable")
            return [cue("おはよう", delivery="whisper", emotion="warm")]

        with patch.object(sg, "channel_count", return_value=2), \
                patch.object(sg, "extract_chunks", side_effect=[[("L", 0)], [("R", 0)]]), \
                patch.object(sg, "engine_ready", return_value=True), \
                patch.object(sg, "elevenlabs_key", return_value=""), \
                patch.object(sg, "mai_transcribe", side_effect=mai) as m, \
                patch.object(sg, "astra_chunk", side_effect=astra) as a:
            out = sg.transcribe(audio, stereo=True, work=self.folder)
        self.assertEqual(m.call_count, 2)
        self.assertEqual(a.call_count, 2)
        self.assertEqual([x["channel"] for x in out], ["left", "right"])
        self.assertEqual(out[0]["delivery"], "whisper")
        self.assertEqual(out[0]["score"], 100)
        self.assertNotIn("emotion", out[1])

    def test_unconfirmed_recheck_does_not_replace_text(self):
        rows = speech.corroborate([cue("ありがとう")], [cue("また来週")])
        notes = []
        with patch.object(sg, "engine_ready", return_value=True), \
                patch.object(sg, "clip_audio", side_effect=OSError("failure")):
            sg.recheck_speech(rows, self.folder / "a.wav", self.folder, None, [], 3, notes)
        self.assertTrue(notes)
        self.assertEqual(rows[0]["text"], "ありがとう")

    def test_settings_invalid_data_and_legacy_client(self):
        with patch.dict("os.environ", {"ASMR_AUTH": "0"}):
            import server
        client = server.app.test_client()
        url = "/api/translate-settings"
        base = dict(style="", glossary="", corrections="")
        self.assertEqual(client.post(url, json={**base, "quality": "invalid"}).status_code, 400)
        self.assertEqual(client.post(url, json={**base, "learn": "1"}).status_code, 400)
        result = client.post(url, json={**base, "quality": "best", "learn": True})
        self.assertEqual(result.json["quality"], "best")
        self.assertTrue(client.post(url, json=base).json["learn"])

    def test_changed_settings_invalidate_progress(self):
        jobs = {"first": ([cue()], "Japanese", [])}
        def pending(mode):
            return dialogue.Progress(self.folder, self.folder, jobs, [mode])
        prev = pending("best")
        prev.remember("one", {1: "first"}, True)
        self.assertIn("one", pending("best").batches)
        self.assertFalse(pending("economy").batches)
        jobs["first"][0][0]["text"] = "修改"
        self.assertFalse(pending("best").batches)

    def test_standard_with_existing_subtitles_and_manual_edits(self):
        work = self.folder / "W"
        work.mkdir()
        (self.folder / sg.LEARN_FILE).write_text("1")
        listing = []
        for i in (0, 1):
            audio = work / f"{i}.wav"
            audio.write_bytes(b"test")
            sg.write_srt(audio.with_suffix(".ja.srt"), [cue()])
            listing.append({"path": f"W/{i}.wav", "srtLang": "ja", "srt": f"W/{i}.ja.srt"})
            if not i:
                dialogue.save_hints(audio, [cue()], [cue("안녕")])
                sg.write_srt(audio.with_suffix(".ko.srt"), [cue("안녕하세요")])
        answers = [{k: "summary" for k in dialogue.PROFILE_FIELDS}, response((0, "반가워요"))]
        with patch.object(sg, "call_openai", side_effect=answers) as api, patch.object(sg, "notify") as notify:
            sg.process_work(work, self.folder, lambda f: (listing,), bytes.decode, set())
            self.assertIn("안녕하세요", api.call_args.args[0])
            notify.assert_not_called()
        self.assertIn("안녕하세요", (work / "0.ko.srt").read_text("utf-8"))
        self.assertIn("반가워요", (work / "1.ko.srt").read_text("utf-8"))

    def test_guide_unavailable_still_translates(self):
        work = self.folder / "test"
        work.mkdir()
        audio = work / "a.mp3"
        audio.write_bytes(b"test")
        track = dict(path="test/a.mp3", srtLang="ja", srt="test/a.ja.srt")
        sg.write_srt(audio.with_suffix(".ja.srt"), [cue()])
        with patch.object(sg, "call_openai", side_effect=[{}, response((0, "안녕"))]), \
                patch.object(sg, "notify") as report:
            sg.process_work(work, self.folder, lambda f: ([track],), bytes.decode, set())
        self.assertTrue(report.called)
        self.assertTrue(audio.with_suffix(".ko.srt").exists())
