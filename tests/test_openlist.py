"""OpenList bridge: local reference video -> Baidu Netdisk (via OpenList) -> signed URL."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

import _load  # noqa: F401  (loads the package)

from arkflex.ark.config import openlist_config
from arkflex.ark.errors import ArkError
from arkflex.ark.openlist import OpenListClient, upload_reference_video
from arkflex.ark.store import write_settings


class FakeOpenList:
    """A tiny /api/fs/put + /api/fs/get double that records the raw requests."""

    def __init__(self):
        self.requests = []
        self.files = set()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, payload, status=200):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                outer.requests.append(("PUT", self.path, dict(self.headers), body))
                outer.files.add(unquote(self.headers.get("File-Path", "")))
                self._reply({"code": 200, "message": "success", "data": None})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                outer.requests.append(("POST", self.path, dict(self.headers), body))
                if self.path == "/api/fs/get":
                    requested = json.loads(body.decode("utf-8")).get("path", "")
                    if requested not in outer.files:
                        self._reply({"code": 500, "message": "object not found", "data": None})
                        return
                    # Relative on purpose: the client must join it with base_url.
                    self._reply({"code": 200, "message": "success", "data": {"raw_url": "/p" + requested + "?sign=abc", "size": len(next(r[3] for r in reversed(outer.requests) if r[0] == "PUT" and unquote(r[2].get("File-Path", "")) == requested))}})
                else:
                    self._reply({"code": 404, "message": "not found", "data": None})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class OpenListConfigTest(unittest.TestCase):
    def test_defaults_are_generic_and_private_values_stay_out_of_the_repo(self):
        cfg = openlist_config({})
        self.assertEqual(cfg["base_url"], "")
        self.assertEqual(cfg["token"], "")
        self.assertEqual(cfg["remote_dir"], "/baidu")

    def test_section_is_normalized(self):
        cfg = openlist_config({
            "openlist": {
                "base_url": "https://pan.example.com:8105/",
                "token": " secret ",
                "remote_dir": "baidu/ArkFlex/",
            }
        })
        self.assertEqual(cfg["base_url"], "https://pan.example.com:8105")
        self.assertEqual(cfg["token"], "secret")
        self.assertEqual(cfg["remote_dir"], "/baidu/ArkFlex")

    def test_store_round_trip_never_echoes_token(self):
        work = Path(tempfile.mkdtemp(prefix="arkol-store-"))
        path = work / "config.json"
        state = write_settings(
            openlist_base_url="https://pan.example.com:8105/",
            openlist_token="sensitive-ol-token",
            openlist_remote_dir="/baidu/ArkFlex",
            path=path,
        )
        self.assertEqual(state["openlist"], {
            "baseUrl": "https://pan.example.com:8105",
            "token": True,
            "remoteDir": "/baidu/ArkFlex",
        })
        self.assertNotIn("sensitive-ol-token", json.dumps(state))
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["openlist"]["token"], "sensitive-ol-token")
        cleared = write_settings(openlist_token="", path=path)
        self.assertFalse(cleared["openlist"]["token"])
        self.assertNotIn("token", json.loads(path.read_text(encoding="utf-8"))["openlist"])

    def test_routes_expose_the_openlist_fields(self):
        from arkflex.ark import routes

        self.assertEqual(routes._FIELDS["openlistBaseUrl"], "openlist_base_url")
        self.assertEqual(routes._FIELDS["openlistToken"], "openlist_token")
        self.assertEqual(routes._FIELDS["openlistRemoteDir"], "openlist_remote_dir")


class OpenListClientTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeOpenList()
        self.work = Path(tempfile.mkdtemp(prefix="arkol-"))
        self.video = self.work / "ref.mp4"
        self.video.write_bytes(b"\x00\x00\x00\x1cftypisom" + b"x" * 100)

    def tearDown(self):
        self.fake.close()

    def config(self, **overrides):
        section = {"base_url": self.fake.url, "token": "tok-1", "remote_dir": "/baidu/ArkFlex"}
        section.update(overrides)
        return {"openlist": section}

    def test_upload_puts_the_file_then_returns_a_joined_signed_url(self):
        remote, url = upload_reference_video(str(self.video), config=self.config())
        digest = __import__("hashlib").sha256(self.video.read_bytes()).hexdigest()
        self.assertEqual(remote, f"/baidu/ArkFlex/arkflex-{digest[:24]}.mp4")
        self.assertEqual(url, self.fake.url + "/p" + remote + "?sign=abc")

        put = [r for r in self.fake.requests if r[0] == "PUT"]
        self.assertEqual(len(put), 1)
        _, path, headers, body = put[0]
        self.assertEqual(path, "/api/fs/put")
        self.assertEqual(headers.get("Authorization"), "tok-1")
        self.assertEqual(unquote(headers.get("File-Path", "")), remote)
        self.assertEqual(headers.get("Content-Type"), "application/octet-stream")
        self.assertEqual(headers.get("Content-Length"), str(len(self.video.read_bytes())))
        self.assertEqual(headers.get("Overwrite"), "false")
        self.assertEqual(body, self.video.read_bytes())

        get = [r for r in self.fake.requests if r[0] == "POST"]
        self.assertEqual(len(get), 2, "一次探测是否已存在 + 上传后取签名直链")
        self.assertTrue(all(g[1] == "/api/fs/get" for g in get))
        self.assertEqual([json.loads(g[3].decode("utf-8"))["path"] for g in get], [remote, remote])
        self.assertEqual([r[0] for r in self.fake.requests], ["POST", "PUT", "POST"])

    def test_same_video_second_call_reuses_existing_file_without_put(self):
        remote1, url1 = upload_reference_video(str(self.video), config=self.config())
        remote2, url2 = upload_reference_video(str(self.video), config=self.config())
        self.assertEqual(remote1, remote2)
        self.assertEqual(url1, url2)
        puts = [r for r in self.fake.requests if r[0] == "PUT"]
        self.assertEqual(len(puts), 1, "相同内容第二次不应再 PUT 上传")
        gets = [r for r in self.fake.requests if r[0] == "POST"]
        self.assertEqual(len(gets), 3, "第二次只需重新取签名直链")
        self.assertFalse(any("remove" in r[1] or "delete" in r[1] for r in self.fake.requests))

    def test_different_content_gets_a_different_content_addressed_file(self):
        remote1, _ = upload_reference_video(str(self.video), config=self.config())
        other = self.work / "other.mp4"
        other.write_bytes(self.video.read_bytes() + b"different")
        remote2, _ = upload_reference_video(str(other), config=self.config())
        self.assertNotEqual(remote1, remote2)
        puts = [r for r in self.fake.requests if r[0] == "PUT"]
        self.assertEqual(len(puts), 2)

    def test_missing_config_gives_an_actionable_error(self):
        with self.assertRaises(ArkError) as caught:
            upload_reference_video(str(self.video), config={})
        self.assertIn("OpenList", str(caught.exception))
        self.assertIn("插件设置", str(caught.exception))

    def test_local_file_checks_happen_before_any_request(self):
        wrong = self.work / "ref.avi"
        wrong.write_bytes(b"x")
        with self.assertRaises(ArkError) as caught:
            upload_reference_video(str(wrong), config=self.config())
        self.assertIn("MP4 / MOV", str(caught.exception))
        with self.assertRaises(ArkError) as caught:
            upload_reference_video(str(self.work / "missing.mp4"), config=self.config())
        self.assertIn("找不到", str(caught.exception))
        small = self.work / "big.mp4"
        small.write_bytes(b"x" * 32)
        import arkflex.ark.openlist as module

        saved = module.VIDEO_MAX_BYTES
        module.VIDEO_MAX_BYTES = 16
        try:
            with self.assertRaises(ArkError) as caught:
                upload_reference_video(str(small), config=self.config())
            self.assertIn("上限", str(caught.exception))
        finally:
            module.VIDEO_MAX_BYTES = saved
        self.assertEqual(self.fake.requests, [], "nothing is uploaded when local validation fails")

    def test_absolute_and_loopback_raw_urls_are_handled(self):
        client = OpenListClient("https://pan.example.com:8105", "t")
        with mock.patch.object(OpenListClient, "get_file", return_value={"raw_url": "https://pan.example.com:8105/p/a.mp4?sign=x"}):
            self.assertEqual(client.raw_url("/baidu/a.mp4"), "https://pan.example.com:8105/p/a.mp4?sign=x")
        with mock.patch.object(OpenListClient, "get_file", return_value={"raw_url": "http://127.0.0.1:5244/p/a.mp4?sign=x"}):
            with self.assertRaises(ArkError) as caught:
                client.raw_url("/baidu/a.mp4")
            self.assertIn("站点 URL", str(caught.exception))

    def test_bad_token_surfaces_openlist_code(self):
        client = OpenListClient(self.fake.url, "bad")
        with mock.patch.object(OpenListClient, "get_file", side_effect=ArkError("OpenList 返回错误（code=401）：token is invalidated")):
            with self.assertRaises(ArkError) as caught:
                client.raw_url("/baidu/a.mp4")
            self.assertIn("401", str(caught.exception))


class FakeArkClient:
    def __init__(self):
        self.submitted = None

    def submit_video(self, payload):
        self.submitted = payload
        return "task-1"

    def wait_video(self, task_id, poll_seconds=2.0, timeout=900.0):
        return {"id": task_id, "status": "succeeded", "content": {"video_url": "http://127.0.0.1:1/x.mp4"}}

    def download(self, url, dest_dir, filename=None, timeout=600.0):
        target = Path(dest_dir) / (filename or "out.mp4")
        target.write_bytes(b"x")
        return target


class ArkVideoOpenListTest(unittest.TestCase):
    def setUp(self):
        from arkflex.nodes import video as video_module

        self.video_module = video_module
        self.fake = FakeArkClient()
        self.calls = []
        self.saved = (video_module.client_for, video_module.output_dir, video_module.upload_reference_video)

        def fake_upload(path):
            self.calls.append(path)
            return "/baidu/ArkFlex/arkflex-1234abcd-ref.mp4", "https://pan.example.com:8105/p/baidu/ArkFlex/arkflex-1234abcd-ref.mp4?sign=abc"

        video_module.upload_reference_video = fake_upload
        video_module.output_dir = lambda kind: Path(tempfile.mkdtemp(prefix="arkol-out-"))
        video_module.client_for = lambda *a, **k: (self.fake, type("E", (), {"name": "standard", "base_url": "", "is_ark": True})())

    def tearDown(self):
        self.video_module.client_for, self.video_module.output_dir, self.video_module.upload_reference_video = self.saved

    def args(self, **overrides):
        values = dict(
            profile="standard",
            prompt="参考这段视频的运镜和动作",
            model="doubao-seedance-2-6-flash-261215",
            mode=self.video_module.MODES[3],
            resolution="720p",
            ratio="16:9",
            duration=5,
            width=0,
            height=0,
            length=0,
            fps=24,
            generate_audio=True,
            output_format="mp4",
            base_url_override="",
            api_key_override="",
            seed=-1,
            watermark=False,
            timeout=10,
            poll_seconds=1,
            extra_json="",
        )
        values.update(overrides)
        return values

    def test_ref_video_path_is_uploaded_via_openlist_and_used_as_reference_video(self):
        self.video_module.ArkVideo().generate(**self.args(ref_video_path="/tmp/local-ref.mp4"))
        self.assertEqual(self.calls, ["/tmp/local-ref.mp4"])
        parts = {p["type"]: p for p in self.fake.submitted["content"] if p["type"] != "text"}
        self.assertEqual(parts["video_url"]["role"], "reference_video")
        self.assertTrue(parts["video_url"]["video_url"]["url"].startswith("https://pan.example.com:8105/p/baidu/"))

    def test_ref_video_url_and_path_are_mutually_exclusive_and_upload_never_runs(self):
        with self.assertRaises(ArkError) as caught:
            self.video_module.ArkVideo().generate(
                **self.args(ref_video_url="https://example.invalid/a.mp4", ref_video_path="/tmp/local-ref.mp4")
            )
        self.assertIn("二选一", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_ref_video_path_only_applies_to_reference_mode(self):
        with self.assertRaises(ArkError) as caught:
            self.video_module.ArkVideo().generate(
                **self.args(mode=self.video_module.MODES[0], ref_video_path="/tmp/local-ref.mp4")
            )
        self.assertIn("参考素材", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_seedance_edit_mode_sends_edit_task_with_video_and_reference_image(self):
        saved_url = self.video_module.tensor_to_data_url
        self.video_module.tensor_to_data_url = lambda _img: "data:image/jpeg;base64,STUB"
        try:
            self.video_module.ArkVideo().generate(
                **self.args(mode=self.video_module.MODES[4], prompt="把@video1的人物替换为@image1", ref_video_path="/tmp/local-ref.mp4", ref_image1=object(), length=312)
            )
        finally:
            self.video_module.tensor_to_data_url = saved_url
        self.assertEqual(self.calls, ["/tmp/local-ref.mp4"])
        payload = self.fake.submitted
        self.assertEqual(payload["omni_reference_task_type"], "edit")
        self.assertEqual(payload["ratio"], "adaptive")
        self.assertEqual(payload["duration"], -1)
        self.assertIs(payload["watermark"], False)
        non_text = [p for p in payload["content"] if p["type"] != "text"]
        roles = [p["role"] for p in non_text]
        self.assertIn("reference_video", roles)
        self.assertIn("reference_image", roles)
        self.assertEqual(payload["content"][0]["text"], "把@video1的人物替换为@image1")

    def test_seedance_edit_mode_requires_a_video_before_any_upload(self):
        with self.assertRaises(ArkError) as caught:
            self.video_module.ArkVideo().generate(**self.args(mode=self.video_module.MODES[4]))
        self.assertIn("视频编辑模式需要", str(caught.exception))
        self.assertEqual(self.calls, [])

    def test_explicit_ref_video_url_still_works_without_openlist(self):
        self.video_module.ArkVideo().generate(**self.args(ref_video_url="https://example.invalid/ref.mp4"))
        self.assertEqual(self.calls, [])
        parts = {p["type"]: p for p in self.fake.submitted["content"] if p["type"] != "text"}
        self.assertEqual(parts["video_url"]["video_url"]["url"], "https://example.invalid/ref.mp4")


if __name__ == "__main__":
    unittest.main()
