"""Sand AI (Magi) through its Ark-compatible surface.

The interesting bits are the places where Sand is *not* Ark: ratio is always
sent, resolution is pinned, `enhance_prompt` is tri-state, and the terminal
status set includes `expired`.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import _load  # noqa: F401  (loads the package)

from arkflex.ark.config import SAND, SAND_BASE_URL, profile_names, sand_endpoints, sand_models
from arkflex.ark.errors import ArkError
from arkflex.nodes import sand_video as sand
from arkflex.nodes import video as video_module
from arkflex.nodes import common


def _fake_data_url(image):
    return f"data:image/png;base64,STUB-{getattr(image, 'name', 'x')}"


class TensorStub:
    name = "img"


class SandConnectionTest(unittest.TestCase):
    def test_the_compat_surface_is_the_default(self):
        endpoint = sand_endpoints({"sand": {}})[SAND]
        self.assertEqual(endpoint.base_url, SAND_BASE_URL)
        self.assertEqual(profile_names(SAND)[0], SAND)
        self.assertEqual(sand_models({"sand": {}})["video"], "magi-2")

    def test_key_and_model_come_from_the_sand_section(self):
        cfg = {"sand": {"api_key": "k-123", "base_url": SAND_BASE_URL + "/", "video_model": "magi-2-preview"}}
        endpoint = sand_endpoints(cfg)[SAND]
        self.assertEqual(endpoint.api_key, "k-123")
        self.assertEqual(endpoint.base_url, SAND_BASE_URL, "trailing slash is normalised")
        self.assertEqual(sand_models(cfg)["video"], "magi-2-preview")

    def test_the_video_profile_widget_lists_sand(self):
        combo = common.profile_input("video", SAND, "sand")
        options, opts = combo
        self.assertIn("sand", options)
        self.assertEqual(opts["default"], "sand")


class SandPayloadTest(unittest.TestCase):
    def setUp(self):
        self._saved = sand.tensor_to_data_url
        sand.tensor_to_data_url = _fake_data_url

    def tearDown(self):
        sand.tensor_to_data_url = self._saved

    def test_text_only_has_one_text_part(self):
        payload = sand.build_payload(
            model="magi-2", prompt="海浪拍岸", mode=sand.MODES[0], ratio="16:9", seconds=5
        )
        self.assertEqual(payload["resolution"], "1080p")
        self.assertEqual(payload["ratio"], "16:9")
        self.assertEqual(payload["content"], [{"type": "text", "text": "海浪拍岸"}])
        self.assertNotIn("seed", payload, "-1 means let the server pick")
        self.assertNotIn("enhance_prompt", payload, "omitted = the model default")

    def test_ratio_is_always_sent_even_with_a_first_frame(self):
        payload = sand.build_payload(
            model="magi-2",
            prompt="推近",
            mode=sand.MODES[1],
            ratio="9:16",
            seconds=5,
            first_frame=TensorStub(),
        )
        self.assertEqual(payload["ratio"], "9:16", "Sand requires ratio; Ark would reject it")
        parts = payload["content"]
        self.assertEqual(parts[1]["role"], "first_frame")
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_first_and_last_frame_roles(self):
        payload = sand.build_payload(
            model="magi-2",
            prompt="过渡",
            mode=sand.MODES[2],
            ratio="16:9",
            seconds=5,
            first_frame=TensorStub(),
            last_frame=TensorStub(),
        )
        roles = [part.get("role") for part in payload["content"] if part["type"] == "image_url"]
        self.assertEqual(roles, ["first_frame", "last_frame"])

    def test_reference_mode_marks_every_image_as_reference(self):
        payload = sand.build_payload(
            model="magi-2",
            prompt="同一角色",
            mode=sand.MODES[3],
            ratio="16:9",
            seconds=5,
            refs=[TensorStub(), None, TensorStub()],
        )
        roles = [part.get("role") for part in payload["content"] if part["type"] == "image_url"]
        self.assertEqual(roles, ["reference_image", "reference_image"], "None slots are skipped")

    def test_missing_images_are_explained(self):
        with self.assertRaises(ArkError):
            sand.build_payload(model="magi-2", prompt="x", mode=sand.MODES[1], ratio="16:9", seconds=5)
        with self.assertRaises(ArkError):
            sand.build_payload(model="magi-2", prompt="x", mode=sand.MODES[3], ratio="16:9", seconds=5)
        with self.assertRaises(ArkError):
            sand.build_payload(model="magi-2", prompt="   ", mode=sand.MODES[0], ratio="16:9", seconds=5)

    def test_enhance_prompt_tristate_and_seed(self):
        on = sand.build_payload(
            model="magi-2",
            prompt="x",
            mode=sand.MODES[0],
            ratio="16:9",
            seconds=5,
            enhance_prompt=sand.TRISTATE[1],
            seed=7,
        )
        self.assertIs(on["enhance_prompt"], True)
        self.assertEqual(on["seed"], 7)
        off = sand.build_payload(
            model="magi-2",
            prompt="x",
            mode=sand.MODES[0],
            ratio="16:9",
            seconds=5,
            enhance_prompt=sand.TRISTATE[2],
        )
        self.assertIs(off["enhance_prompt"], False)

    def test_custom_model_overrides_the_combo(self):
        payload = sand.build_payload(
            model="magi-2",
            prompt="x",
            mode=sand.MODES[0],
            ratio="16:9",
            seconds=5,
            custom_model="magi-3-preview",
        )
        self.assertEqual(payload["model"], "magi-3-preview")

    def test_pixels_become_a_ratio_and_frames_become_seconds(self):
        self.assertEqual(sand.ratio_for(1920, 1080), "16:9")
        self.assertEqual(sand.ratio_for(1080, 1920), "9:16")
        self.assertEqual(sand.ratio_for(1024, 1024), "1:1")
        self.assertEqual(sand.ratio_for(0, 0, "9:16"), "9:16")
        self.assertEqual(sand.duration_for(0, 5), 5)
        self.assertEqual(sand.duration_for(120, 5, 24), 5, "frames win over the duration widget")
        self.assertEqual(sand.duration_for(1000, 5, 24), 30, "clamped to Sand's 30s ceiling")
        self.assertEqual(sand.duration_for(0, 2), 4, "clamped to Sand's 4s floor")
        self.assertEqual(sand.ratio_for(1920, 1080, "adaptive"), "adaptive", "explicit adaptive wins over pixels")
        self.assertIn("adaptive", sand.RATIOS)
        self.assertEqual(sand.duration_for(0, -1), -1, "-1 lets Sand pick the duration")
        self.assertEqual(sand.duration_for(0, 45), 30, "clamped to 30s")

    def test_adaptive_ratio_minus_one_duration_and_prompt_length_limit(self):
        payload = sand.build_payload(
            model="magi-2", prompt="x", mode=sand.MODES[0], ratio="adaptive",
            seconds=sand.duration_for(0, -1),
        )
        self.assertEqual(payload["ratio"], "adaptive")
        self.assertEqual(payload["duration"], -1)
        self.assertIs(payload["generate_audio"], True)
        self.assertNotIn("omni_reference_task_type", payload, "Sand Ark compat only supports auto; omit it")
        with self.assertRaises(ArkError) as caught:
            sand.build_payload(model="magi-2", prompt="x" * 15001, mode=sand.MODES[0], ratio="16:9", seconds=5)
        self.assertIn("15,000", str(caught.exception))
        # exactly at the limit is accepted
        ok = sand.build_payload(model="magi-2", prompt="x" * 15000, mode=sand.MODES[0], ratio="16:9", seconds=5)
        self.assertEqual(len(ok["content"][0]["text"]), 15000)


class SandStatusTest(unittest.TestCase):
    def test_expired_ends_the_poll_loop(self):
        """Sand reports `expired` where Ark says `failed`."""
        from arkflex.ark import client as client_module

        calls = []

        class FakeClient(client_module.ArkClient):
            def get(self, path):  # noqa: D401 - test double
                calls.append(path)
                return {"status": "expired", "error": {"code": "generation_timeout", "message": "超时"}}

        fake = FakeClient("https://example.invalid", "k")
        with self.assertRaises(ArkError) as caught:
            fake.wait_video("123", poll_seconds=0.2, timeout=2)
        self.assertIn("generation_timeout", str(caught.exception))
        self.assertEqual(len(calls), 1, "one poll is enough; expired is terminal")


class SandStoreTest(unittest.TestCase):
    """The Settings dialog writes into config.json's own `sand` section."""

    def test_sand_settings_round_trip(self):
        import tempfile
        from pathlib import Path

        from arkflex.ark import store

        target = Path(tempfile.mkdtemp(prefix="sandcfg-")) / "config.json"
        store.write_settings(
            sand_api_key="k-1",
            sand_base_url="https://example.invalid/compatible/ark/api/v3",
            sand_video_model="magi-2-preview",
            path=target,
        )
        body = store.presence(target)
        self.assertTrue(body["sand"]["apiKey"])
        self.assertEqual(body["sand"]["baseUrl"], "https://example.invalid/compatible/ark/api/v3")
        self.assertEqual(body["sand"]["videoModel"], "magi-2-preview")
        self.assertEqual(store.read_config(target)["sand"]["api_key"], "k-1")
        self.assertNotIn("k-1", str(body), "presence must never echo the secret")

    def test_clearing_the_key_removes_it(self):
        import tempfile
        from pathlib import Path

        from arkflex.ark import store

        target = Path(tempfile.mkdtemp(prefix="sandcfg-")) / "config.json"
        store.write_settings(sand_api_key="k-1", path=target)
        store.write_settings(sand_api_key="", path=target)
        self.assertFalse(store.presence(target)["sand"]["apiKey"])
        self.assertNotIn("api_key", store.read_config(target)["sand"])


class BatchTensor:
    """A ComfyUI IMAGE batch: (B, H, W, C) with indexable frames."""

    def __init__(self, count):
        self.ndim = 4
        self.shape = (count, 8, 8, 3)
        self._frames = [TensorStub() for _ in range(count)]

    def __getitem__(self, index):
        return self._frames[index]


class SandBatchRefsTest(unittest.TestCase):
    """Reference count is not fixed by the node: a batch expands into many refs."""

    def setUp(self):
        self._saved = sand.tensor_to_data_url
        sand.tensor_to_data_url = _fake_data_url

    def tearDown(self):
        sand.tensor_to_data_url = self._saved

    def test_one_socket_with_a_batch_becomes_many_reference_images(self):
        payload = sand.build_payload(
            model="magi-2",
            prompt="同一角色换三套衣服",
            mode=sand.MODES[3],
            ratio="16:9",
            seconds=5,
            refs=[BatchTensor(3), None, None],
        )
        roles = [part.get("role") for part in payload["content"] if part["type"] == "image_url"]
        self.assertEqual(roles, ["reference_image"] * 3)

    def test_several_sockets_and_batches_accumulate(self):
        payload = sand.build_payload(
            model="magi-2",
            prompt="多图",
            mode=sand.MODES[3],
            ratio="16:9",
            seconds=5,
            refs=[BatchTensor(2), TensorStub(), None],
        )
        count = sum(1 for part in payload["content"] if part.get("role") == "reference_image")
        self.assertEqual(count, 3)

    def test_over_ten_references_is_refused_before_billing(self):
        with self.assertRaises(ArkError) as caught:
            sand.build_payload(
                model="magi-2",
                prompt="太多",
                mode=sand.MODES[3],
                ratio="16:9",
                seconds=5,
                refs=[BatchTensor(11)],
            )
        self.assertIn("10", str(caught.exception))

    def test_reference_video_and_audio_become_url_parts(self):
        payload = sand.build_payload(
            model="magi-2",
            prompt="看这个动作",
            mode=sand.MODES[3],
            ratio="16:9",
            seconds=5,
            refs=[TensorStub()],
            ref_video="asset://101",
            ref_audio="https://example.invalid/a.mp3",
        )
        parts = {part["type"]: part for part in payload["content"] if part["type"] != "text"}
        self.assertEqual(parts["video_url"]["role"], "reference_video")
        self.assertEqual(parts["video_url"]["video_url"]["url"], "asset://101")
        self.assertEqual(parts["audio_url"]["role"], "reference_audio")

    def test_first_frame_mode_refuses_mixed_references(self):
        with self.assertRaises(ArkError):
            sand.build_payload(
                model="magi-2",
                prompt="首帧",
                mode=sand.MODES[1],
                ratio="16:9",
                seconds=5,
                first_frame=TensorStub(),
                refs=[TensorStub()],
            )
        with self.assertRaises(ArkError):
            sand.build_payload(
                model="magi-2",
                prompt="首尾帧",
                mode=sand.MODES[2],
                ratio="16:9",
                seconds=5,
                first_frame=TensorStub(),
                last_frame=TensorStub(),
                ref_video="asset://9",
            )


class FakeClient:
    """Stands in for ArkClient so the node's upload step is observable."""

    def __init__(self):
        self.uploaded = []
        self.submitted = None

    def upload_asset(self, path, timeout=600.0):
        self.uploaded.append(path)
        return "777"

    def submit_video(self, payload):
        self.submitted = payload
        return "task-1"

    def wait_video(self, task_id, poll_seconds=2.0, timeout=900.0):
        return {"id": task_id, "status": "succeeded", "content": {"video_url": "http://127.0.0.1:1/x.mp4"}}

    def download(self, url, dest_dir, filename=None, timeout=600.0):
        from pathlib import Path

        target = Path(dest_dir) / (filename or "out.mp4")
        target.write_bytes(b"x")
        return target


class SandUploadTest(unittest.TestCase):
    def _setup(self):
        import tempfile
        from pathlib import Path

        fake = FakeClient()
        uploads = []
        saved = (sand.client_for, sand.tensor_to_data_url, sand.output_dir, sand.upload_reference_video)
        sand.tensor_to_data_url = _fake_data_url
        sand.output_dir = lambda kind: Path(tempfile.mkdtemp(prefix="sandout-"))
        sand.client_for = lambda *a, **k: (fake, type("E", (), {"name": "sand", "base_url": ""})())

        def fake_openlist(local_path):
            uploads.append(local_path)
            return "/baidu/arkflex-abc123.mp4", "https://pan.example.invalid/p/baidu/arkflex-abc123.mp4?sign=abc"

        sand.upload_reference_video = fake_openlist
        return fake, uploads, saved

    def _restore(self, saved):
        sand.client_for, sand.tensor_to_data_url, sand.output_dir, sand.upload_reference_video = saved

    def _args(self, **overrides):
        values = dict(
            profile="sand", prompt="参考这个动作", model="magi-2", mode=sand.MODES[3], ratio="16:9",
            duration=5, width=0, height=0, length=0, fps=24, generate_audio=True,
            enhance_prompt=sand.TRISTATE[0], output_format="mp4", base_url_override="",
            api_key_override="", seed=-1, watermark=False, timeout=10, poll_seconds=1, extra_json="",
            ref_image1=TensorStub(),
        )
        values.update(overrides)
        return values

    def test_local_video_uses_openlist_signed_url_and_audio_uses_sand_asset_upload(self):
        import tempfile
        from pathlib import Path

        fake, uploads, saved = self._setup()
        try:
            video = Path(tempfile.mkdtemp(prefix="sandvid-")) / "ref.mp4"
            video.write_bytes(b"fake")
            audio = video.with_name("ref.mp3")
            audio.write_bytes(b"fake")
            sand.SandVideo().generate(**self._args(ref_video_path=str(video), ref_audio_path=str(audio)))
        finally:
            self._restore(saved)
        self.assertEqual(uploads, [str(video)], "本地参考视频走共享 OpenList 内容寻址上传")
        self.assertEqual(fake.uploaded, [str(audio)], "参考音频仍走 Sand /v1/assets")
        parts = {part["type"]: part for part in fake.submitted["content"] if part["type"] != "text"}
        self.assertEqual(parts["video_url"]["video_url"]["url"], "https://pan.example.invalid/p/baidu/arkflex-abc123.mp4?sign=abc")
        self.assertEqual(parts["audio_url"]["audio_url"]["url"], "asset://777")

    def test_explicit_video_url_skips_openlist_and_asset_upload(self):
        fake, uploads, saved = self._setup()
        try:
            sand.SandVideo().generate(**self._args(ref_video_url="asset://999"))
        finally:
            self._restore(saved)
        self.assertEqual(uploads, [], "显式 URL/asset 不再上传")
        self.assertEqual(fake.uploaded, [], "an explicit URL means no upload")
        parts = {part["type"]: part for part in fake.submitted["content"] if part["type"] != "text"}
        self.assertEqual(parts["video_url"]["video_url"]["url"], "asset://999")

    def test_local_video_path_and_url_are_mutually_exclusive_before_upload(self):
        fake, uploads, saved = self._setup()
        try:
            with self.assertRaises(ArkError) as caught:
                sand.SandVideo().generate(**self._args(ref_video_path="/should/not/be/uploaded.mp4", ref_video_url="asset://999"))
        finally:
            self._restore(saved)
        self.assertIn("二选一", str(caught.exception))
        self.assertEqual(uploads, [])
        self.assertEqual(fake.uploaded, [])
        self.assertIsNone(fake.submitted)

    def test_ref_video_path_only_applies_to_reference_mode_before_upload(self):
        fake, uploads, saved = self._setup()
        try:
            with self.assertRaises(ArkError) as caught:
                sand.SandVideo().generate(**self._args(mode=sand.MODES[0], ref_video_path="/should/not/be/uploaded.mp4"))
        finally:
            self._restore(saved)
        self.assertIn("参考素材", str(caught.exception))
        self.assertEqual(uploads, [])
        self.assertEqual(fake.uploaded, [])
        self.assertIsNone(fake.submitted)


class MultipartFieldTest(unittest.TestCase):
    def test_asset_upload_uses_the_file_field(self):
        from arkflex.ark.client import build_multipart

        body = build_multipart({}, [("ref.mp4", b"abc", "video/mp4")], "BOUND", field="file")
        text = body.decode("utf-8", "replace")
        self.assertIn('name="file"', text)
        self.assertIn('filename="ref.mp4"', text)
        self.assertNotIn('name="image[]"', text)

    def test_image_upload_keeps_the_old_field_name(self):
        from arkflex.ark.client import build_multipart

        body = build_multipart({}, [("a.png", b"x", "image/png")], "BOUND")
        self.assertIn('name="image[]"', body.decode("utf-8", "replace"))

    def test_asset_endpoint_is_at_the_origin(self):
        from arkflex.ark.client import ArkClient

        client = ArkClient("https://api.example.invalid/compatible/ark/api/v3", "k")
        self.assertEqual(client.asset_origin(), "https://api.example.invalid")


class ArkBatchRefsTest(unittest.TestCase):
    """The Ark node gets the same batch expansion, so both nodes behave alike."""

    def test_ark_reference_batches_expand_too(self):
        from arkflex.nodes import video as video_module

        saved = video_module.tensor_to_data_url
        video_module.tensor_to_data_url = _fake_data_url
        try:
            content = video_module.build_content(
                prompt="同一个角色", mode=video_module.MODES[3], refs=[BatchTensor(2), TensorStub()]
            )
        finally:
            video_module.tensor_to_data_url = saved
        roles = [part["role"] for part in content if part["type"] == "image_url"]
        self.assertEqual(roles, ["reference_image", "reference_image", "reference_image"])


class ArkReferenceMediaTest(unittest.TestCase):
    """Ark's omni-reference task: images + video + audio, mutually exclusive with
    first-frame / first+last, and audio is the only media it will inline."""

    def setUp(self):
        self._saved = video_module.tensor_to_data_url
        video_module.tensor_to_data_url = _fake_data_url

    def tearDown(self):
        video_module.tensor_to_data_url = self._saved

    def test_reference_video_and_audio_become_url_parts(self):
        content = video_module.build_content(
            prompt="同一角色，按这段动作重演",
            mode=video_module.MODES[3],
            refs=[TensorStub()],
            ref_video="https://example.invalid/ref.mp4",
            ref_audio="asset://88",
        )
        parts = {part["role"]: part for part in content if part.get("role")}
        self.assertEqual(parts["reference_image"]["type"], "image_url")
        self.assertEqual(parts["reference_video"]["video_url"]["url"], "https://example.invalid/ref.mp4")
        self.assertEqual(parts["reference_audio"]["audio_url"]["url"], "asset://88")

    def test_video_alone_is_a_valid_reference_task(self):
        content = video_module.build_content(
            prompt="沿用这段镜头运动", mode=video_module.MODES[3], ref_video="asset://7"
        )
        self.assertEqual([part["type"] for part in content], ["text", "video_url"])

    def test_frame_modes_refuse_reference_media(self):
        for mode in (video_module.MODES[1], video_module.MODES[2]):
            with self.assertRaises(ArkError) as caught:
                video_module.build_content(
                    prompt="x",
                    mode=mode,
                    first_frame=TensorStub(),
                    last_frame=TensorStub() if mode == video_module.MODES[2] else None,
                    ref_video="asset://7",
                )
            self.assertIn("互斥", str(caught.exception))

    def test_reference_mode_needs_something(self):
        with self.assertRaises(ArkError):
            video_module.build_content(prompt="只有提示词", mode=video_module.MODES[3])

    def test_local_audio_is_inlined(self):
        from arkflex.nodes import common as common_module

        wav = Path(tempfile.mkdtemp(prefix="arkaud-")) / "a.wav"
        wav.write_bytes(b"RIFF0000WAVE")
        url = common_module.audio_file_to_data_url(str(wav))
        self.assertTrue(url.startswith("data:audio/wav;base64,"))
        mp3 = wav.with_suffix(".mp3")
        mp3.write_bytes(b"ID3")
        self.assertTrue(common_module.audio_file_to_data_url(str(mp3)).startswith("data:audio/mpeg;base64,"))

    def test_local_audio_rejects_wrong_type_and_size(self):
        from arkflex.nodes import common as common_module

        work = Path(tempfile.mkdtemp(prefix="arkaud-"))
        ogg = work / "a.ogg"
        ogg.write_bytes(b"x")
        with self.assertRaises(ArkError) as caught:
            common_module.audio_file_to_data_url(str(ogg))
        self.assertIn("WAV / MP3", str(caught.exception))

        big = work / "big.wav"
        big.write_bytes(b"0" * 32)
        with self.assertRaises(ArkError) as caught:
            common_module.audio_file_to_data_url(str(big), limit=16)
        self.assertIn("上限", str(caught.exception))

        missing = work / "nope.wav"
        with self.assertRaises(ArkError):
            common_module.audio_file_to_data_url(str(missing))


if __name__ == "__main__":
    unittest.main()
