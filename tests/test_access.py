import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import access  # noqa: E402

TOKEN = "abcdefghjk"


class CheckTest(unittest.TestCase):
    def test_pc_itself_needs_no_code(self):
        self.assertEqual(access.check(TOKEN, "/api/works", "127.0.0.1", "localhost:8974"), (True, False))
        self.assertEqual(access.check(TOKEN, "/", "::1", "[::1]:8974"), (True, False))

    def test_dns_rebinding_through_localhost_is_refused(self):
        # 다른 사이트 이름이 127.0.0.1 로 풀려 PC 브라우저가 보낸 요청
        self.assertEqual(access.check(TOKEN, "/api/works", "127.0.0.1", "evil.example:8974"), (False, False))

    def test_other_device_without_code_is_refused(self):
        self.assertEqual(access.check(TOKEN, "/api/meta/RJ01234567", "192.168.0.23", "192.168.0.10:8974"),
                         (False, False))

    def test_wrong_code_is_refused(self):
        self.assertEqual(access.check(TOKEN, "/", "192.168.0.23", "192.168.0.10:8974", query_token="nope"),
                         (False, False))
        self.assertEqual(access.check(TOKEN, "/", "192.168.0.23", "192.168.0.10:8974", cookie_token="nope"),
                         (False, False))

    def test_code_in_address_lets_in_and_sets_cookie(self):
        self.assertEqual(access.check(TOKEN, "/", "192.168.0.23", "192.168.0.10:8974", query_token=TOKEN),
                         (True, True))

    def test_cookie_lets_in(self):
        self.assertEqual(access.check(TOKEN, "/api/audio/x.mp3", "192.168.0.23", "192.168.0.10:8974",
                                      cookie_token=TOKEN), (True, False))

    def test_manifest_and_icon_stay_open(self):
        for path in access.OPEN_PATHS:
            self.assertEqual(access.check(TOKEN, path, "192.168.0.23", "192.168.0.10:8974"), (True, False))


class TokenTest(unittest.TestCase):
    def setUp(self):
        self._env = os.environ.pop("ASMR_TOKEN", None)

    def tearDown(self):
        if self._env is not None:
            os.environ["ASMR_TOKEN"] = self._env

    def test_token_is_created_once_and_reused(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cache" / "access_token.txt"
            first = access.load_token(path)
            self.assertEqual(len(first), access.TOKEN_LENGTH)
            self.assertTrue(set(first) <= set(access.ALPHABET))
            self.assertEqual(access.load_token(path), first)

    def test_environment_variable_wins(self):
        os.environ["ASMR_TOKEN"] = "fromenv"
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(access.load_token(Path(d) / "t.txt"), "fromenv")


if __name__ == "__main__":
    unittest.main()
