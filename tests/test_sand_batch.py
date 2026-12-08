"""Sand AI offline batches: JSONL shape, result parsing, and the two-part nodes.

Batches are the cheap path (0.3 元/秒) that runs on idle capacity, so the tests
care about the things that silently cost money or lose rows: a duplicate
`custom_id`, a payload in the wrong (Ark-compatible) shape, or a fetch that
re-downloads and re-counts rows already taken.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import _load  # noqa: F401  (loads the package)

from arkflex.ark.errors import ArkError
from arkflex.nodes import sand_batch as batch
from arkflex.nodes import sand_video as sand


def _fake_data_url(image):
    return f"data:image/png;base64,STUB-{getattr(image, 'name', 'x')}"


class TensorStub:
    name = "img"


class BatchBodyTest(unittest.TestCase):
    def setUp(self):
        self._saved = batch.tensor_to_data_url
        batch.tensor_to_data_url = _fake_data_url

    def tearDown(self):
        batch.tensor_to_data_url = self._saved

    def test_text_row_uses_the_native_v2_shape(self):
        body = batch.build_batch_body(
            model="magi-2", prompt="海浪拍岸", mode=batch.BATCH_MODES[0], ratio="9:16", seconds=5
        )
        self.assertEqual(body["parts"], [{"type": "text", "text": "海浪拍岸"}])
        self.assertEqual(body["aspectRatio"], "9:16", "v2 用 aspectRatio，不是 ratio")
        self.assertEqual(body["resolution"], "1080p")
        self.assertIs(body["generateAudio"], True, "v2 用 camelCase")
        self.assertNotIn("content", body, "不能混用 Ark 兼容的 content/ratio")
        self.assertNotIn("seed", body, "-1 = 不传")
        self.assertNotIn("watermark", body, "服务端拒绝该字段：Invalid parameter 'watermark'")
        self.assertNotIn("enhancePrompt", body, "省略 = 用模型默认")

    def test_reference_row_inlines_images(self):
        body = batch.build_batch_body(
            model="magi-2",
            prompt="同一角色",
            mode=batch.BATCH_MODES[1],
            ratio="16:9",
            seconds=4,
            refs=[TensorStub(), TensorStub(), None],
        )
        images = [part for part in body["parts"] if part["type"] == "reference_image"]
        self.assertEqual(len(images), 2)
        self.assertTrue(images[0]["image"]["url"].startswith("data:image/png;base64,"))
        self.assertNotIn("role", images[0], "原生 v2 不收 role（批量做不了首帧/尾帧）")

    def test_reference_mode_needs_an_image(self):
        with self.assertRaises(ArkError):
            batch.build_batch_body(
                model="magi-2", prompt="x", mode=batch.BATCH_MODES[1], ratio="16:9", seconds=4
            )

    def test_over_ten_references_is_refused(self):
        class Batch:
            ndim = 4
            shape = (11, 4, 4, 3)

            def __getitem__(self, index):
                return TensorStub()

        with self.assertRaises(ArkError) as caught:
            batch.build_batch_body(
                model="magi-2", prompt="x", mode=batch.BATCH_MODES[1], ratio="16:9", seconds=4, refs=[Batch()]
            )
        self.assertIn("10", str(caught.exception))

    def test_enhance_prompt_and_seed(self):
        body = batch.build_batch_body(
            model="magi-2",
            prompt="x",
            mode=batch.BATCH_MODES[0],
            ratio="16:9",
            seconds=4,
            enhance_prompt=sand.TRISTATE[2],
            seed=9,
        )
        self.assertIs(body["enhancePrompt"], False)
        self.assertEqual(body["seed"], 9)


class CustomIdTest(unittest.TestCase):
    def test_rejects_blank_long_and_control_chars(self):
        for bad in ("", "   ", "x" * 65, "a\tb"):
            with self.assertRaises(ArkError):
                batch.check_custom_id(bad)
        self.assertEqual(batch.check_custom_id("  S03  "), "S03", "首尾空白会被裁掉")

    def test_duplicates_are_refused_before_upload(self):
        body = {"model": "magi-2", "parts": [{"type": "text", "text": "x"}], "duration": 4}
        with self.assertRaises(ArkError) as caught:
            batch.make_jsonl([("S01", body), ("S01", body)])
        self.assertIn("重复", str(caught.exception))

    def test_jsonl_is_one_object_per_line(self):
        body = {"model": "magi-2", "parts": [{"type": "text", "text": "x"}], "duration": 4}
        blob = batch.make_jsonl([("S01", body), ("S02", body)])
        lines = blob.decode("utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            value = json.loads(line)
            self.assertEqual(set(value), {"custom_id", "body"})


class ResultParseTest(unittest.TestCase):
    def test_skips_blank_and_partial_trailing_lines(self):
        text = '\n'.join(
            [
                '{"custom_id":"S01","status":"succeeded","output":{"videoUrl":"https://x/1.mp4"}}',
                "",
                '{"custom_id":"S02","status":"failed","error":{"code":"batch_expired"}}',
                '{"custom_id":"S03","status":"succeeded","outp',  # 传输中断的半行
            ]
        )
        rows = batch.parse_results(text)
        self.assertEqual([r["custom_id"] for r in rows], ["S01", "S02"])

    def test_summarize_mentions_pause(self):
        text = batch.summarize(
            {"total": 10, "completed": 4, "succeeded": 3, "failed": 1, "running": 2},
            {"reason": "insufficient_credits"},
        )
        self.assertIn("4/10", text)
        self.assertIn("失败 1", text)
        self.assertIn("insufficient_credits", text)


class FakeClient:
    def __init__(self, states, manifest):
        self.states = list(states)
        self.manifest = manifest
        self.downloaded: list[str] = []
        self.created = None
        self.calls = 0

    def get_batch(self, batch_id, timeout=60.0):
        self.calls += 1
        return self.states[min(self.calls - 1, len(self.states) - 1)]

    def batch_result(self, batch_id, timeout=300.0):
        return self.manifest

    def download(self, url, dest_dir, filename=None, timeout=600.0):
        self.downloaded.append(url)
        target = Path(dest_dir) / (filename or "out.mp4")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"mp4")
        return target

    def create_batch(self, jsonl, completion_window="72h", idempotency_key=None, timeout=600.0):
        self.created = {"jsonl": jsonl, "window": completion_window, "key": idempotency_key}
        return {"id": "987654321", "status": "running", "totalCount": 1, "expiresAt": "2026-12-11T00:00:00Z"}


class FakeEndpoint:
    name = "sand"
    base_url = "https://api.sandai.cn"


class BatchNodesTest(unittest.TestCase):
    def setUp(self):
        self._saved = (batch.client_for, batch.output_dir, batch.tensor_to_data_url)
        self.client = FakeClient(
            states=[{"status": "running", "progress": {"total": 2, "completed": 0}}],
            manifest=(
                '{"custom_id":"S01","status":"succeeded","output":{"videoUrl":"https://x/1.mp4"}}\n'
                '{"custom_id":"S02","status":"failed","error":{"code":"generation_failed"}}\n'
            ),
        )
        batch.client_for = lambda *a, **k: (self.client, FakeEndpoint())
        # 固定同一个输出目录：否则第二次 fetch 会看到"新目录"，测不出「不重复下载」
        self.out_root = Path(tempfile.mkdtemp(prefix="sandbatch-"))
        batch.output_dir = lambda kind: self.out_root
        batch.tensor_to_data_url = _fake_data_url

    def tearDown(self):
        batch.client_for, batch.output_dir, batch.tensor_to_data_url = self._saved

    def test_submit_sends_one_row_with_an_idempotency_key(self):
        node = batch.SandBatchSubmit()
        batch_id, info = node.submit(
            profile="sand",
            prompt="海浪拍岸",
            model="magi-2",
            mode=batch.BATCH_MODES[0],
            ratio="16:9",
            duration=5,
            generate_audio=True,
            enhance_prompt=sand.TRISTATE[0],
            completion_window="72h",
            custom_id="S01",
            idempotency_key="retry-1",
            base_url_override="",
            api_key_override="",
            seed=-1,
            extra_json="",
        )
        self.assertEqual(batch_id, "987654321")
        self.assertEqual(self.client.created["key"], "retry-1", "重试必须复用同一个 Idempotency-Key")
        row = json.loads(self.client.created["jsonl"].decode().strip())
        self.assertEqual(row["custom_id"], "S01")
        self.assertEqual(row["body"]["model"], "magi-2")
        self.assertIn("batch_id", json.loads(info))

    def test_fetch_downloads_successes_and_reports_failures(self):
        node = batch.SandBatchFetch()
        paths, status, info = node.fetch(
            profile="sand",
            batch_id="987654321",
            wait_seconds=0,
            poll_seconds=1,
            limit=4,
            download=True,
            output_format="mp4",
            prefix="sand-batch",
            base_url_override="",
            api_key_override="",
        )
        self.assertEqual(self.client.calls, 1, "wait_seconds=0 只查一次，不死等")
        self.assertEqual(len(paths.splitlines()), 1)
        self.assertEqual(self.client.downloaded, ["https://x/1.mp4"])
        parsed = json.loads(info)
        self.assertEqual(parsed["failed"], ["S02:generation_failed"])
        self.assertIn("running", status)

    def test_fetch_is_idempotent_for_already_taken_rows(self):
        node = batch.SandBatchFetch()
        kwargs = dict(
            profile="sand",
            batch_id="987654321",
            wait_seconds=0,
            poll_seconds=1,
            limit=4,
            download=True,
            output_format="mp4",
            prefix="sand-batch",
            base_url_override="",
            api_key_override="",
        )
        node.fetch(**kwargs)
        paths2, _, info2 = node.fetch(**kwargs)
        self.assertEqual(len(paths2.splitlines()), 1, "已下载的行仍然算「已取到」")
        self.assertEqual(len(self.client.downloaded), 1, "但不能重复下载")
        self.assertEqual(json.loads(info2)["downloaded"], 1)


class BatchHttpTest(unittest.TestCase):
    """The wire contract: /v2/batches lives at the origin, not under the Ark prefix."""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        seen = {"posts": [], "gets": []}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, payload, ctype="application/json"):
                blob = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)

            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length)
                seen["posts"].append(
                    {
                        "path": self.path,
                        "ctype": self.headers.get("content-type"),
                        "idem": self.headers.get("idempotency-key"),
                        "auth": self.headers.get("authorization"),
                        "raw": raw,
                    }
                )
                self._send({"id": "42", "status": "running", "totalCount": 1})

            def do_GET(self):
                seen["gets"].append({"path": self.path, "accept": self.headers.get("accept")})
                if self.path.endswith("/result"):
                    self._send(b'{"custom_id":"S01","status":"succeeded"}\n', "application/x-ndjson")
                else:
                    self._send({"id": "42", "status": "running", "progress": {"total": 1}})

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.seen = seen
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def _client(self):
        from arkflex.ark.client import ArkClient

        return ArkClient(f"http://127.0.0.1:{self.server.server_port}/compatible/ark/api/v3", "k-test")

    def test_create_batch_uploads_a_file_at_the_origin(self):
        self._client().create_batch(
            b'{"custom_id":"S01","body":{}}\n',
            completion_window="24h",
            idempotency_key="retry-7",
        )
        post = self.seen["posts"][-1]
        self.assertEqual(post["path"], "/v2/batches", "批量在服务根路径，不在 /compatible/ark 下")
        self.assertTrue(post["ctype"].startswith("multipart/form-data"))
        self.assertEqual(post["auth"], "Bearer k-test")
        self.assertEqual(post["idem"], "retry-7", "重复提交靠它去重")
        self.assertIn(b'name="file"', post["raw"])
        self.assertIn(b'name="completionWindow"', post["raw"])

    def test_get_and_result_paths(self):
        client = self._client()
        client.get_batch("42")
        self.assertEqual(self.seen["gets"][-1]["path"], "/v2/batches/42")
        text = client.batch_result("42")
        self.assertEqual(self.seen["gets"][-1]["path"], "/v2/batches/42/result")
        self.assertIn("S01", text, "结果清单是 NDJSON 原样返回，不做 JSON 解析")


if __name__ == "__main__":
    unittest.main()
