"""CPU-only contract checks. Does not install ComfyUI or load any model."""
import argparse
import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import h3


def options(folder, **kwargs):
    values = dict(mode="t2v", image=None, prompt_file=None, width=None, height=None,
                  seconds=None, seed=None, run_dir=str(folder), submit=False,
                  server="http://127.0.0.1:8188", timeout=1)
    values.update(kwargs)
    return argparse.Namespace(**values)


def of_type(graph, kind):
    return [n for n in graph.values() if n["class_type"] == kind]


class Workflows(unittest.TestCase):
    def test_official_topology_and_exposed_defaults(self):
        for mode in ("t2v", "i2v"):
            graph, _, _ = h3.workflow_for(options("unused", mode=mode))
            node = of_type(graph, "MiniMaxH3ImageToVideo")[0]
            self.assertEqual("first_frame" in node["inputs"], mode == "i2v")
            self.assertNotIn("last_frame", node["inputs"])
            # Wrapper defaults override stale defaults INSIDE the subgraph (2s/6 steps).
            self.assertEqual(of_type(graph, "PrimitiveFloat")[0]["inputs"]["value"], 5)
            self.assertEqual(sorted(n["inputs"]["value"] for n in of_type(graph, "PrimitiveInt")), [8, 20])
            self.assertIs(of_type(graph, "PrimitiveBoolean")[0]["inputs"]["value"], False)
            self.assertEqual(of_type(graph, "CreateVideo")[0]["inputs"]["fps"], 24)
            self.assertIn("audio", of_type(graph, "CreateVideo")[0]["inputs"])
            self.assertEqual(of_type(graph, "KSamplerSelect")[0]["inputs"]["sampler_name"], "res_multistep")
            self.assertEqual(of_type(graph, "SaveVideo")[0]["inputs"]["format.codec"], "auto")
            self.assertFalse(of_type(graph, "GetImageSize"))  # Disconnected UI example.
            for n in graph.values():
                for v in n["inputs"].values():
                    if isinstance(v, list):
                        self.assertIn(v[0], graph)

    def test_smoke_overrides_and_invalid_dimensions(self):
        g, _, _ = h3.workflow_for(options("unused", width=608, height=352, seconds=5, seed=42))
        self.assertEqual(of_type(g, "MiniMaxH3ImageToVideo")[0]["inputs"]["width"], 608)
        self.assertFalse(of_type(g, "ResolutionSelector"))
        self.assertEqual(of_type(g, "RandomNoise")[0]["inputs"]["noise_seed"], 42)
        for changes in ({"width": 608}, {"width": 600, "height": 352}, {"seconds": 0}):
            with self.assertRaises(ValueError):
                h3.workflow_for(options("unused", **changes))

    def test_unknown_schema_fails_closed(self):
        ui = h3.read_json(h3.BASE / "official/t2v.json")
        ui["definitions"]["subgraphs"][0]["nodes"][0]["widgets_values"].append("unexpected")
        with self.assertRaises(ValueError):
            h3.compile_workflow(ui)

    def test_dry_run_never_contacts_server(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(h3, "fetch", side_effect=AssertionError("network")):
            folder = Path(tmp) / "dry"
            h3.run(options(folder, mode="i2v"))
            self.assertTrue((folder / "prompt.json").exists())
            self.assertTrue((folder / "input.png").exists())
            self.assertFalse((folder / "job.json").exists())
            with self.assertRaises(FileExistsError):
                h3.run(options(folder))

    def test_missing_node_or_model_rejected(self):
        graph = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "missing"}}}
        with self.assertRaises(ValueError):
            h3.validate_nodes(graph, {})
        info = {"UNETLoader": {"input": {"required": {"unet_name": [["installed"], {}]}}}}
        with self.assertRaises(ValueError):
            h3.validate_nodes(graph, info)


class OfficialFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        image = f"https://raw.githubusercontent.com/{h3.TEMPLATES}/abc/input/sample.png"
        self.data = {"https://example.invalid/t2v": b"t2v", "https://example.invalid/i2v": b"i2v", image: b"png"}
        digest = {url: hashlib.sha256(raw).hexdigest() for url, raw in self.data.items()}
        h3.write_json(self.base / "sources.lock.json", {
            "template_commit": "abc",
            "templates": {m: {"url": f"https://example.invalid/{m}", "sha256": digest[f"https://example.invalid/{m}"]}
                          for m in ("t2v", "i2v")},
            "sample_image": {"name": "sample.png", "sha256": digest[image]}})
        self.lock = (self.base / "sources.lock.json").read_bytes()

    def official(self, fetch):
        with patch.object(h3, "BASE", self.base), patch.object(h3, "fetch", side_effect=fetch) as mock, \
                contextlib.redirect_stdout(None):
            try:
                h3.official(argparse.Namespace())
            finally:
                self.assertEqual((self.base / "sources.lock.json").read_bytes(), self.lock)
        return mock.call_count

    def test_fetches_missing_and_stale_but_skips_valid(self):
        self.assertEqual(self.official(self.data.__getitem__), 3)
        folder = self.base / "official"
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()},
                         {"t2v.json": b"t2v", "i2v.json": b"i2v", "sample.png": b"png"})
        self.assertEqual(self.official(AssertionError("network")), 0)
        (folder / "i2v.json").write_bytes(b"stale")
        self.assertEqual(self.official(self.data.__getitem__), 1)
        self.assertEqual((folder / "i2v.json").read_bytes(), b"i2v")

    def test_hash_mismatch_writes_nothing(self):
        with self.assertRaises(RuntimeError):
            self.official(lambda url: b"tampered")
        self.assertFalse((self.base / "official").exists())


class MockComfy(BaseHTTPRequestHandler):
    posts = []
    status = "success"
    response_has_video = True
    uploaded = False

    def log_message(self, *args):
        pass

    def reply(self, obj):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        if self.path == "/object_info":
            self.reply({kind: {"input": {}, "output": ["*", "*"]} for kind in h3.WIDGETS})
        elif self.path.startswith("/history/"):
            if self.status == "pending":
                self.reply({})
            else:
                output = {"92": {"images": [{"filename": "movie.mp4", "subfolder": "issue51", "type": "output"}]}}
                self.reply({"test-prompt": {"status": {"status_str": self.status, "completed": self.status == "success"},
                           "outputs": output if self.response_has_video else {}}})
        elif self.path.startswith("/view?"):
            self.reply(b"fixture video bytes; not an actual encoded MP4")
        else:
            self.send_error(404)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).posts.append(self.path)
        if self.path == "/upload/image":
            type(self).uploaded = True
            self.reply({"name": "uploaded.png", "subfolder": "", "type": "input"})
        elif self.path == "/prompt":
            payload = json.loads(data)
            for node in payload["prompt"].values():
                if node["class_type"] == "LoadImage":
                    assert self.uploaded and node["inputs"]["image"] == "uploaded.png"
            self.reply({"prompt_id": "test-prompt", "node_errors": {}})
        else:
            self.send_error(404)


@contextlib.contextmanager
def server(status="success", video=True):
    MockComfy.posts = []; MockComfy.uploaded = False
    MockComfy.status = status; MockComfy.response_has_video = video
    s = ThreadingHTTPServer(("127.0.0.1", 0), MockComfy)
    t = threading.Thread(target=s.serve_forever, daemon=True); t.start()
    try:
        yield f"http://127.0.0.1:{s.server_port}"
    finally:
        s.shutdown(); s.server_close(); t.join()


class ApiLifecycle(unittest.TestCase):
    def test_i2v_upload_submit_collect_and_resume_without_resubmission(self):
        with tempfile.TemporaryDirectory() as tmp, server() as url:
            folder = Path(tmp) / "run"
            args = options(folder, mode="i2v", submit=True, server=url)
            h3.run(args)
            self.assertEqual(MockComfy.posts, ["/upload/image", "/prompt"])
            result = h3.read_json(folder / "result.json")
            self.assertEqual(result["files"][0]["sha256"], h3.sha(folder / "92_movie.mp4"))
            h3.collect(args)
            self.assertEqual(MockComfy.posts.count("/prompt"), 1)

    def test_error_and_missing_video_are_not_success(self):
        for status, video in (("error", True), ("success", False)):
            with tempfile.TemporaryDirectory() as tmp, server(status, video) as url:
                folder = Path(tmp) / "run"
                with self.assertRaises(RuntimeError):
                    h3.run(options(folder, submit=True, server=url))
                self.assertFalse((folder / "result.json").exists())
                self.assertTrue((folder / "history.json").exists())

    def test_timeout_keeps_job_and_never_interrupts_other_jobs(self):
        with tempfile.TemporaryDirectory() as tmp, server("pending") as url:
            folder = Path(tmp) / "run"
            with self.assertRaises(TimeoutError):
                h3.run(options(folder, submit=True, server=url, timeout=0))
            self.assertTrue((folder / "job.json").exists())
            self.assertEqual(MockComfy.posts, ["/prompt"])


if __name__ == "__main__":
    unittest.main()
