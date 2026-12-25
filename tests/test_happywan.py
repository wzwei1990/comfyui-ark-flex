"""阿里云百炼 HappyWan：请求体形状、模式互斥、任务状态映射。

HappyWan 与 Sand 的差别在这里被逐条钉住：业务空间专属域名、大写任务状态、
`duration` 是秒、编辑任务必须 -1、首尾帧与参考素材互斥、视频不接受 base64。
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import _load  # noqa: F401  (loads the package)

from arkflex.ark.config import DASHSCOPE, dashscope_endpoints, dashscope_models, profile_names
from arkflex.ark.errors import ArkError
from arkflex.nodes import happywan_video as hw


def _fake_data_url(image):
    return f"data:image/png;base64,STUB-{getattr(image, 'name', 'x')}"


class TensorStub:
    name = "img"


class ConnectionTest(unittest.TestCase):
    def test_workspace_and_region_build_the_base_url(self):
        cfg = {"dashscope": {"workspace_id": "ws-abc", "region": "cn-hongkong", "api_key": "k"}}
        endpoint = dashscope_endpoints(cfg)[DASHSCOPE]
        self.assertEqual(endpoint.base_url, "https://ws-abc.cn-hongkong.maas.aliyuncs.com")
        self.assertEqual(endpoint.api_key, "k")
        self.assertEqual(dashscope_models(cfg)["video"], "happywan")
        self.assertEqual(profile_names(DASHSCOPE)[0], DASHSCOPE)

    def test_without_workspace_there_is_no_base_url(self):
        self.assertEqual(dashscope_endpoints({"dashscope": {}})[DASHSCOPE].base_url, "")


class PayloadTest(unittest.TestCase):
    def setUp(self):
        self._saved = hw.tensor_to_data_url
        hw.tensor_to_data_url = _fake_data_url

    def tearDown(self):
        hw.tensor_to_data_url = self._saved

    def test_text_mode_has_no_media_and_a_seconds_duration(self):
        body = hw.build_payload(mode=hw.MODES[0], model="happywan-prime", prompt="海浪拍岸", duration=5)
        self.assertEqual(body["input"]["prompt"], "海浪拍岸")
        self.assertNotIn("media", body["input"], "文生视频不传 media")
        params = body["parameters"]
        self.assertEqual(params["reference_task_type"], "auto")
        self.assertEqual(params["duration"], 5, "HappyWan 的 duration 就是秒")
        self.assertEqual(params["resolution"], "1080P")
        self.assertIs(params["audio"], True)
        self.assertNotIn("return_last_frame", params, "默认不要求尾帧")

    def test_first_frame_sets_role_and_forces_adaptive(self):
        body = hw.build_payload(
            mode=hw.MODES[1], model="happywan", prompt="推近", duration=4,
            ratio="16:9", first_frame=TensorStub(),
        )
        media = body["input"]["media"]
        self.assertEqual([m["type"] for m in media], ["first_frame"])
        self.assertTrue(media[0]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(body["parameters"]["ratio"], "adaptive", "首尾帧按官方示例强制 adaptive")

    def test_first_and_last_frame(self):
        body = hw.build_payload(
            mode=hw.MODES[3], model="happywan", prompt="过渡", duration=5,
            first_frame=TensorStub(), last_frame=TensorStub(),
        )
        self.assertEqual([m["type"] for m in body["input"]["media"]], ["first_frame", "last_frame"])


    def test_first_frame_mode_absorbs_a_last_frame(self):
        # studio 的 i2v 清单同时声明 first_frame / last_frame，用同一份实现；
        # 所以"首帧模式收到尾帧"必须变成 first+last，而不是丢掉尾帧。
        body = hw.build_payload(
            mode=hw.MODES[1], model="happywan", prompt="x", duration=5,
            first_frame=TensorStub(), last_frame=TensorStub(),
        )
        self.assertEqual([m["type"] for m in body["input"]["media"]], ["first_frame", "last_frame"])

    def test_reference_mode_carries_images_video_and_audio(self):
        body = hw.build_payload(
            mode=hw.MODES[4], model="happywan", prompt="同一角色", duration=6,
            refs=[TensorStub(), TensorStub()],
            ref_video_url="https://example.invalid/ref.mp4",
            ref_audio_url="data:audio/wav;base64,AAAA",
        )
        types = [m["type"] for m in body["input"]["media"]]
        self.assertEqual(types, ["reference_image", "reference_image", "reference_video", "reference_audio"])
        self.assertEqual(body["parameters"]["reference_task_type"], "reference")

    def test_reference_video_refuses_inline_base64(self):
        with self.assertRaises(ArkError) as caught:
            hw.build_payload(
                mode=hw.MODES[4], model="happywan", prompt="x", duration=5,
                ref_video_url="data:video/mp4;base64,AAAA",
            )
        self.assertIn("不支持内联", str(caught.exception))

    def test_frame_modes_refuse_reference_media(self):
        with self.assertRaises(ArkError) as caught:
            hw.build_payload(
                mode=hw.MODES[1], model="happywan", prompt="x", duration=5,
                first_frame=TensorStub(), refs=[TensorStub()],
            )
        self.assertIn("互斥", str(caught.exception))

    def test_edit_forces_adaptive_and_minus_one(self):
        body = hw.build_payload(
            mode=hw.MODES[5], model="happywan", prompt="把外套换成红色", duration=9,
            ratio="16:9", ref_video_url="https://example.invalid/in.mp4",
        )
        params = body["parameters"]
        self.assertEqual(params["reference_task_type"], "edit")
        self.assertEqual(params["ratio"], "adaptive")
        self.assertEqual(params["duration"], -1, "编辑任务必须 -1")

    def test_edit_carries_reference_images_and_audio_alongside_the_video(self):
        body = hw.build_payload(
            mode=hw.MODES[5], model="happywan", prompt="按参考图替换人物", duration=-1,
            refs=[TensorStub()], ref_video_url="https://example.invalid/in.mp4",
            ref_audio_url="https://example.invalid/a.mp3",
        )
        types = [part.get("type") for part in body["input"]["media"]]
        self.assertEqual(types, ["reference_video", "reference_image", "reference_audio"])
        self.assertEqual(body["parameters"]["reference_task_type"], "edit")
        self.assertEqual(body["parameters"]["duration"], -1)

    def test_extend_does_not_take_reference_images(self):
        body = hw.build_payload(
            mode=hw.MODES[6], model="happywan", prompt="继续", duration=8,
            refs=[TensorStub()], ref_video_url="https://example.invalid/in.mp4",
        )
        self.assertEqual([part["type"] for part in body["input"]["media"]], ["reference_video"])

    def test_extend_keeps_duration_but_forces_adaptive(self):
        body = hw.build_payload(
            mode=hw.MODES[6], model="happywan", prompt="继续", duration=8,
            ratio="9:16", ref_video_url="https://example.invalid/in.mp4",
        )
        params = body["parameters"]
        self.assertEqual(params["reference_task_type"], "extend")
        self.assertEqual(params["ratio"], "adaptive")
        self.assertEqual(params["duration"], 8)

    def test_edit_requires_a_video(self):
        with self.assertRaises(ArkError):
            hw.build_payload(mode=hw.MODES[5], model="happywan", prompt="x", duration=5)

    def test_return_last_frame_flag(self):
        body = hw.build_payload(
            mode=hw.MODES[0], model="happywan", prompt="x", duration=4, return_last_frame=True
        )
        self.assertIs(body["parameters"]["return_last_frame"], True)

    def test_too_many_reference_images(self):
        class Batch:
            ndim = 4
            shape = (51, 2, 2, 3)

            def __getitem__(self, index):
                return TensorStub()

        with self.assertRaises(ArkError) as caught:
            hw.build_payload(
                mode=hw.MODES[4], model="happywan", prompt="x", duration=5, refs=[Batch()]
            )
        self.assertIn("50", str(caught.exception))


class OpenListLocalVideoTest(unittest.TestCase):
    def test_ref_video_path_uploads_through_openlist_for_edit(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock

        calls = {}

        class FakeClient:
            def submit_dashscope_task(self, payload):
                calls["payload"] = payload
                return "task-12345678"

            def wait_dashscope_task(self, task_id, *, poll_seconds=15.0, timeout=1800.0):
                calls["task_id"] = task_id
                return {"output": {"video_url": "https://example.invalid/out.mp4"}}

            def download(self, url, dest_dir, *, filename=None, timeout=600.0):
                path = Path(dest_dir) / (filename or "out.mp4")
                path.write_bytes(b"mp4")
                return path

        saved = hw.tensor_to_data_url
        hw.tensor_to_data_url = _fake_data_url
        try:
            with tempfile.TemporaryDirectory() as td:
                with mock.patch.object(hw, "client_for", return_value=(FakeClient(), SimpleNamespace(name="dashscope", base_url="https://example.invalid"))), \
                     mock.patch.object(hw, "upload_reference_video", return_value=("/baidu/ArkFlex/x.mp4", "https://pan.example.invalid/p/x.mp4?sign=abc")) as upload, \
                     mock.patch.object(hw, "output_dir", return_value=Path(td)):
                    hw.HappyWanVideo().generate(
                        profile="dashscope", prompt="按参考图替换人物", model="happywan", mode="视频编辑 / edit",
                        resolution="1080P", ratio="adaptive", duration=-1, width=0, height=0, length=0, fps=24,
                        audio=True, return_last_frame=False, output_format="mp4", watermark=False,
                        base_url_override="", api_key_override="", poll_seconds=2, timeout=30, extra_json="",
                        ref_video_path="ref.mp4", ref_image1=TensorStub(),
                    )
            upload.assert_called_once_with("ref.mp4")
            media = calls["payload"]["input"]["media"]
            self.assertEqual([m["type"] for m in media], ["reference_video", "reference_image"])
            self.assertEqual(media[0]["url"], "https://pan.example.invalid/p/x.mp4?sign=abc")
            self.assertEqual(calls["payload"]["parameters"]["reference_task_type"], "edit")
            self.assertEqual(calls["payload"]["parameters"]["duration"], -1)
        finally:
            hw.tensor_to_data_url = saved

    def test_ref_video_path_and_ref_video_url_are_mutually_exclusive_before_upload(self):
        from unittest import mock

        saved = hw.tensor_to_data_url
        hw.tensor_to_data_url = _fake_data_url
        try:
            with mock.patch.object(hw, "client_for", return_value=(None, None)), \
                 mock.patch.object(hw, "upload_reference_video") as upload:
                with self.assertRaises(ArkError) as caught:
                    hw.HappyWanVideo().generate(
                        profile="dashscope", prompt="x", model="happywan", mode="视频编辑 / edit",
                        resolution="1080P", ratio="adaptive", duration=-1, width=0, height=0, length=0, fps=24,
                        audio=True, return_last_frame=False, output_format="mp4", watermark=False,
                        base_url_override="", api_key_override="", poll_seconds=2, timeout=30, extra_json="",
                        ref_video_url="https://example.invalid/in.mp4", ref_video_path="ref.mp4",
                    )
            self.assertIn("二选一", str(caught.exception))
            upload.assert_not_called()
        finally:
            hw.tensor_to_data_url = saved


class TimeoutFloorTest(unittest.TestCase):
    def test_timeout_floor_uses_the_observed_30s_edit_duration(self):
        # 实测：30s/1080P 编辑 16:45:46 提交 → 17:37:09 完成，共 3083 秒。
        self.assertEqual(hw.effective_timeout(30, 2400), 5100.0)
        self.assertEqual(hw.effective_timeout(13, 900), 2550.0)
        self.assertEqual(hw.effective_timeout(45, 900), 7350.0)
        self.assertEqual(hw.effective_timeout(5, 3600), 3600.0)
        self.assertEqual(hw.effective_timeout(-1, 0), 900.0)


class DurationAndRatioTest(unittest.TestCase):
    def test_seconds_come_from_frames_first_and_are_clamped(self):
        self.assertEqual(hw.seconds_for(120, 5, 24), 5)
        self.assertEqual(hw.seconds_for(0, 3, 24), 3)
        self.assertEqual(hw.seconds_for(0, 1, 24), 2, "下限 2 秒")
        self.assertEqual(hw.seconds_for(0, 90, 24), 45, "上限 45 秒")

    def test_ratio_from_pixels(self):
        self.assertEqual(hw._ratio_for(1920, 1080), "16:9")
        self.assertEqual(hw._ratio_for(1080, 1920), "9:16")
        self.assertEqual(hw._ratio_for(1024, 1024), "1:1")
        self.assertEqual(hw._ratio_for(0, 0, "adaptive"), "adaptive")

    def test_task_type_mapping(self):
        self.assertEqual(hw.task_type_for(hw.MODES[0]), "auto")
        self.assertEqual(hw.task_type_for(hw.MODES[3]), "auto")
        self.assertEqual(hw.task_type_for(hw.MODES[4]), "reference")
        self.assertEqual(hw.task_type_for(hw.MODES[5]), "edit")
        self.assertEqual(hw.task_type_for(hw.MODES[6]), "extend")


class DashScopeHttpTest(unittest.TestCase):
    """创建任务必须带 X-DashScope-Async；状态是大写的；失败信息在 output.code/message。"""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        seen = {"posts": [], "gets": [], "polls": 0}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, payload):
                blob = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)

            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length)
                seen["posts"].append(
                    {"path": self.path, "async": self.headers.get("x-dashscope-async"),
                     "auth": self.headers.get("authorization"), "body": json.loads(raw or b"{}")}
                )
                self._send({"output": {"task_id": "task-1", "task_status": "PENDING"}, "request_id": "r1"})

            def do_GET(self):
                seen["gets"].append(self.path)
                seen["polls"] += 1
                if seen["polls"] == 1:
                    self._send({"output": {"task_id": "task-1", "task_status": "RUNNING"}})
                elif seen["polls"] == 2:
                    self._send({"output": {"task_id": "task-1", "task_status": "SUCCEEDED",
                                           "video_url": "http://127.0.0.1:1/out.mp4"},
                                "usage": {"fps": 24, "duration": 5}})
                else:
                    self._send({"output": {"task_id": "task-1", "task_status": "FAILED",
                                           "code": "DataInspectionFailed", "message": "内容不合规"}})

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.seen = seen
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        # 这个 mock 是按"第几次轮询"给状态的，用例之间必须重置，否则互相污染
        self.seen["polls"] = 0
        self.seen["posts"].clear()
        self.seen["gets"].clear()

    def _client(self):
        from arkflex.ark.client import ArkClient

        return ArkClient(f"http://127.0.0.1:{self.server.server_port}", "k-test")

    def test_submit_path_and_async_header(self):
        task_id = self._client().submit_dashscope_task({"model": "happywan", "input": {"prompt": "x"}})
        self.assertEqual(task_id, "task-1")
        post = self.seen["posts"][-1]
        self.assertEqual(post["path"], "/api/v1/services/aigc/video-generation/video-synthesis")
        self.assertEqual(post["async"], "enable", "缺这个头会报 does not support synchronous calls")
        self.assertEqual(post["auth"], "Bearer k-test")

    def test_poll_until_succeeded(self):
        task = self._client().wait_dashscope_task("task-1", poll_seconds=1, timeout=10)
        self.assertEqual(task["output"]["task_status"], "SUCCEEDED")
        self.assertEqual(self.seen["gets"][-1], "/api/v1/tasks/task-1")

    def test_failed_status_surfaces_code_and_message(self):
        client = self._client()
        for _ in range(2):
            client.get_dashscope_task("task-1")
        with self.assertRaises(ArkError) as caught:
            client.wait_dashscope_task("task-1", poll_seconds=1, timeout=10)
        self.assertIn("DataInspectionFailed", str(caught.exception))
        self.assertIn("内容不合规", str(caught.exception))


class BaseUrlPrecedenceTest(unittest.TestCase):
    """粘一次完整地址就够：base_url 优先，workspace/region 可从它反推。"""

    def test_base_url_wins_and_parts_are_derived(self):
        from arkflex.ark.config import dashscope_endpoints, dashscope_host_parts

        cfg = {"dashscope": {"base_url": "https://ws-1.cn-hongkong.maas.aliyuncs.com/", "api_key": "k"}}
        self.assertEqual(
            dashscope_endpoints(cfg)[DASHSCOPE].base_url,
            "https://ws-1.cn-hongkong.maas.aliyuncs.com",
            "结尾斜杠会被去掉",
        )
        parts = dashscope_host_parts(cfg)
        self.assertEqual((parts["workspace_id"], parts["region"]), ("ws-1", "cn-hongkong"))

    def test_workspace_only_falls_back_to_the_default_region(self):
        from arkflex.ark.config import DASHSCOPE_REGIONS, dashscope_endpoints

        cfg = {"dashscope": {"workspace_id": "ws-2"}}
        self.assertEqual(
            dashscope_endpoints(cfg)[DASHSCOPE].base_url,
            f"https://ws-2.{DASHSCOPE_REGIONS[0]}.maas.aliyuncs.com",
            "只给 workspace 时按默认地域 cn-beijing 拼",
        )


if __name__ == "__main__":
    unittest.main()
