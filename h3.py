#!/usr/bin/env python3
"""Issue 51: official H3 templates -> local ComfyUI API. No cloud provisioning."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

BASE = Path(__file__).resolve().parent
TEMPLATES = "Comfy-Org/workflow_templates"
COMFY = "Comfy-Org/ComfyUI"
# Widget order for the reviewed official templates, not a general UI converter.
# None denotes a frontend-only widget (e.g. seed randomization).
WIDGETS = {
    "VAELoader": ["vae_name"],
    "UNETLoader": ["unet_name", "weight_dtype"],
    "CLIPLoader": ["clip_name", "type", "device"],
    "RandomNoise": ["noise_seed", None],
    "KSamplerSelect": ["sampler_name"],
    "BasicScheduler": ["scheduler", "steps", "denoise"],
    "MiniMaxH3ImageToVideo": ["prompt", "width", "height", "length"],
    "PrimitiveFloat": ["value"], "PrimitiveInt": ["value", None],
    "PrimitiveBoolean": ["value"], "ComfyMathExpression": ["expression"],
    "LoraLoaderModelOnly": ["lora_name", "strength_model"],
    "ComfySwitchNode": ["switch"],
    "CreateVideo": ["fps", "bit_depth"],
    "SaveVideo": ["filename_prefix", "format", "format.codec"],
    "ResolutionSelector": ["aspect_ratio", "megapixels", "multiple"],
    "LoadImage": ["image", None],
    "ImageScaleToTotalPixels": ["upscale_method", "megapixels", "resolution_steps"],
    "GetImageSize": [], "SamplerCustomAdvanced": [], "BasicGuider": [],
    "VAEDecode": [], "VAEDecodeAudio": [],
}
MISSING = object()


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url, payload=None, timeout=60):
    headers = {"User-Agent": "todo-issue51-h3"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, headers=headers,
                                 data=None if payload is None else json.dumps(payload).encode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {url}: {e.read().decode(errors='replace')[:4000]}") from e


def api(url, payload=None):
    return json.loads(fetch(url, payload))


def nodes_in(workflow):
    yield from workflow["nodes"]
    for graph in workflow.get("definitions", {}).get("subgraphs", []):
        yield from graph["nodes"]


def compile_workflow(workflow):
    """Flatten reviewed one-level subgraphs by following original links."""
    definitions = {g["id"]: g for g in workflow.get("definitions", {}).get("subgraphs", [])}
    result = {}

    def scope(graph, prefix, boundary=None):
        nodes = {n["id"]: n for n in graph["nodes"]}
        links = {l["id"] if isinstance(l, dict) else l[0]: l for l in graph["links"]}
        suboutputs = {}

        def source(link_id):
            link = links[link_id]
            origin, slot = ((link["origin_id"], link["origin_slot"])
                            if isinstance(link, dict) else (link[1], link[2]))
            if origin == -10:
                return boundary[slot]
            if nodes[origin]["type"] in definitions:
                expand(nodes[origin])
                return suboutputs[origin][slot]
            return [prefix + str(origin), slot]

        def expand(node):
            if node["id"] in suboutputs:
                return
            g = definitions[node["type"]]
            if prefix:
                raise ValueError("Nested subgraphs changed upstream; review converter first")
            values = iter(node.get("widgets_values", []))
            parent_inputs = {i["name"]: i for i in node.get("inputs", [])}
            bound = []
            for port in g["inputs"]:
                default = next(values) if port["type"] in ("STRING", "INT", "FLOAT", "BOOLEAN", "COMBO") else MISSING
                inp = parent_inputs.get(port["name"], {})
                bound.append(source(inp["link"]) if inp.get("link") is not None else default)
            if next(values, MISSING) is not MISSING:
                raise ValueError("Unexpected subgraph widget layout")
            suboutputs[node["id"]] = scope(g, str(node["id"]) + ":", bound)

        for node in nodes.values():
            kind = node["type"]
            if kind == "MarkdownNote":
                continue
            if node.get("mode", 0) != 0:
                raise ValueError("Muted/bypassed nodes require converter review")
            if kind in definitions:
                expand(node)
                continue
            if kind not in WIDGETS:
                raise ValueError(f"Unsupported official node: {kind}; review updated template")
            widgets = node.get("widgets_values") or []
            names = WIDGETS[kind]
            if len(widgets) != len(names):
                raise ValueError(f"Widget schema changed: {kind}: {widgets}")
            inputs = {k: v for k, v in zip(names, widgets) if k is not None}
            for inp in node.get("inputs", []):
                if inp.get("link") is not None:
                    value = source(inp["link"])
                    if value is not MISSING:
                        inputs[inp["name"]] = value
            result[prefix + str(node["id"])] = {"class_type": kind, "inputs": inputs}
        if boundary is not None:
            return [source(p["linkIds"][0]) for p in graph["outputs"]]
        return []

    scope(workflow, "")
    return prune(result)


def prune(graph):
    kept = {}

    def visit(key):
        if key in kept:
            return
        node = graph[key]
        kept[key] = node
        for value in node["inputs"].values():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                visit(value[0])

    for key, node in graph.items():
        if node["class_type"] == "SaveVideo":
            visit(key)
    if not kept:
        raise ValueError("Official template has no SaveVideo output")
    return kept


def refresh(args):
    """Metadata/template downloads only; never download model weights here."""
    revision = args.template_ref or api(f"https://api.github.com/repos/{TEMPLATES}/commits/HEAD")["sha"]
    comfy_tag = None
    if args.comfy_ref:
        comfy_ref = args.comfy_ref
    else:
        comfy_tag = api(f"https://api.github.com/repos/{COMFY}/releases/latest")["tag_name"]
        comfy_ref = api(f"https://api.github.com/repos/{COMFY}/commits/{comfy_tag}")["sha"]
    lock = {"created_at": datetime.now(timezone.utc).isoformat(),
            "template_commit": revision, "comfy_commit": comfy_ref, "comfy_tag": comfy_tag,
            "templates": {}, "models": []}
    raw_files, models = {}, {}
    for mode in ("t2v", "i2v"):
        url = f"https://raw.githubusercontent.com/{TEMPLATES}/{revision}/templates/video_minimax_h3_{mode}.json"
        raw = fetch(url)
        workflow = json.loads(raw)
        compile_workflow(workflow)  # Refuse unrecognized future structure before overwriting lock.
        raw_files[mode] = raw
        lock["templates"][mode] = {"url": url, "sha256": hashlib.sha256(raw).hexdigest()}
        for node in nodes_in(workflow):
            for model in node.get("properties", {}).get("models", []):
                models[(model["directory"], model["name"])] = model
    repos = {}
    for (directory, name), model in models.items():
        parsed = urllib.parse.urlparse(model["url"])
        parts = parsed.path.strip("/").split("/")
        if parsed.netloc != "huggingface.co" or parts[2] != "resolve":
            raise ValueError("Unrecognized model URL; review download source")
        repo = "/".join(parts[:2]); filename = "/".join(parts[4:])
        if repo not in ("Comfy-Org/MiniMax-H3", "lightx2v/Minimax-h3-Turbo"):
            raise ValueError(f"New model provider requires review: {repo}")
        if repo not in repos:
            repos[repo] = api(f"https://huggingface.co/api/models/{repo}?blobs=true")
        info = repos[repo]
        item = next(x for x in info["siblings"] if x["rfilename"] == filename)
        lock["models"].append({"repo": repo, "revision": info["sha"], "filename": filename,
                               "directory": directory, "name": name, "size": item["size"],
                               "sha256": item.get("lfs", {}).get("sha256")})
    asset = "transparent_rgb_gaming_mouse.png"
    asset_raw = fetch(f"https://raw.githubusercontent.com/{TEMPLATES}/{revision}/input/{asset}")
    lock["sample_image"] = {"name": asset, "sha256": hashlib.sha256(asset_raw).hexdigest()}
    (BASE / "official").mkdir(exist_ok=True)
    for mode, raw in raw_files.items():
        (BASE / "official" / f"{mode}.json").write_bytes(raw)
    (BASE / "official" / asset).write_bytes(asset_raw)
    write_json(BASE / "sources.lock.json", lock)
    model_plan(lock)


def official(args):
    """Fetch the pinned official files into official/; never touch the lock."""
    lock = read_json(BASE / "sources.lock.json")
    files = [(f"{mode}.json", lock["templates"][mode]["url"], lock["templates"][mode]["sha256"])
             for mode in ("t2v", "i2v")]
    image = lock["sample_image"]
    files.append((image["name"], f"https://raw.githubusercontent.com/{TEMPLATES}/{lock['template_commit']}/input/{image['name']}",
                  image["sha256"]))
    for name, url, expected in files:
        target = BASE / "official" / name
        if target.is_file() and sha(target) == expected:
            print(f"OK: official/{name}")
            continue
        raw = fetch(url)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise RuntimeError(f"Official file hash differs from lock: {url}")
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(raw)
        print(f"Fetched: official/{name}")


def model_plan(lock):
    for model in lock["models"]:
        print(f"{model['size']/1e9:7.2f} GB  {model['directory']}/{model['name']}")
    print(f"Total model download: {sum(m['size'] for m in lock['models'])/1e9:.2f} GB")


def models(args):
    lock = read_json(BASE / "sources.lock.json")
    model_plan(lock)
    if not args.download:
        print("Plan only. Use --download inside the rented GPU instance to fetch weights.")
        return
    from huggingface_hub import hf_hub_download
    root = Path(args.comfy_dir).resolve() / "models"
    root.mkdir(parents=True, exist_ok=True)
    needed = sum(m["size"] for m in lock["models"]
                 if not (root / m["directory"] / m["name"]).exists()
                 or (root / m["directory"] / m["name"]).stat().st_size != m["size"])
    if shutil.disk_usage(root).free < needed + 20 * 1024**3:
        raise RuntimeError("Insufficient space: model downloads plus 20 GiB output/temporary reserve required")
    for model in lock["models"]:
        target = root / model["directory"] / model["name"]
        # Both official repos map directly to these destinations; no second cached copy.
        local_dir = root if model["filename"] == f"{model['directory']}/{model['name']}" else target.parent
        if Path(model["filename"]).name != model["name"]:
            raise ValueError("Unexpected model filename")
        downloaded = Path(hf_hub_download(repo_id=model["repo"], filename=model["filename"],
                                        revision=model["revision"], local_dir=local_dir))
        if downloaded.resolve() != target.resolve():
            raise ValueError("Unexpected download destination")
        if target.stat().st_size != model["size"] or (model["sha256"] and sha(target) != model["sha256"]):
            raise RuntimeError(f"Model integrity failure: {target}")
        print(f"Verified: {target.name}", flush=True)


def workflow_for(args):
    lock = read_json(BASE / "sources.lock.json")
    path = BASE / "official" / f"{args.mode}.json"
    if sha(path) != lock["templates"][args.mode]["sha256"]:
        raise ValueError("Official template hash differs from lock")
    ui = read_json(path)
    graph = compile_workflow(ui)
    if (args.width is None) != (args.height is None):
        raise ValueError("Supply both --width and --height")
    if args.width is not None:
        if min(args.width, args.height) < 32 or args.width % 32 or args.height % 32:
            raise ValueError("Dimensions must be positive multiples of 32")
        if args.width * args.height > 1344 * 768:
            raise ValueError("Initial H3 recipe is limited to 1344x768 pixel area")
    for node in graph.values():
        kind, inputs = node["class_type"], node["inputs"]
        if kind == "MiniMaxH3ImageToVideo":
            if args.prompt_file:
                inputs["prompt"] = Path(args.prompt_file).read_text()
            if args.width is not None:
                inputs.update(width=args.width, height=args.height)
        elif kind == "RandomNoise" and args.seed is not None:
            inputs["noise_seed"] = args.seed
        elif kind == "PrimitiveFloat" and args.seconds is not None:
            if not 4 <= args.seconds <= 15:
                raise ValueError("Use 4–15 seconds for this initial recipe")
            inputs["value"] = args.seconds
        elif kind == "PrimitiveBoolean":
            if inputs["value"] is not False:
                raise ValueError("Upstream enabled turbo; review before running the baseline")
        elif kind == "SaveVideo":
            inputs["filename_prefix"] = f"issue51/{args.mode}_{uuid.uuid4().hex[:12]}"
    if args.mode == "t2v" and args.image:
        raise ValueError("--image is for I2V only")
    return prune(graph), ui, lock


def validate_nodes(graph, info):
    """Check classes, model selections and link slots before queueing."""
    for key, node in graph.items():
        kind = node["class_type"]
        if kind not in info:
            raise ValueError(f"Server missing official node {kind}; check pinned ComfyUI install")
        schema = info[kind].get("input", {})
        fields = {**schema.get("required", {}), **schema.get("optional", {})}
        for name, value in node["inputs"].items():
            if isinstance(value, list):
                source, slot = value
                if source not in graph:
                    raise ValueError(f"Dangling link {key}.{name}")
                outputs = info[graph[source]["class_type"]].get("output", [])
                if not 0 <= slot < len(outputs):
                    raise ValueError(f"Invalid output slot {source}:{slot}")
            elif name in fields and isinstance(fields[name][0], list):
                if value not in fields[name][0]:
                    raise ValueError(f"Unavailable selection: {kind}.{name}={value!r}")
        # New optional/default UI widgets on the pinned server can be absent in older templates.
        for name, spec in schema.get("required", {}).items():
            if name in node["inputs"]:
                continue
            options = spec[1] if len(spec) > 1 else {}
            if "default" in options:
                node["inputs"][name] = options["default"]
            elif spec[0] not in ("COMFY_AUTOGROW_V3", "RESOLUTION_PREVIEW"):
                raise ValueError(f"Required input missing: {kind}.{name}")


def upload_image(server, path):
    data = Path(path).read_bytes()
    boundary = "h3" + uuid.uuid4().hex
    filename = uuid.uuid4().hex + Path(path).suffix.lower()
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{filename}\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(server + "/upload/image", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=120) as response:
        result = json.load(response)
    return "/".join(x for x in (result.get("subfolder", ""), result["name"]) if x)


def collect(args):
    folder = Path(args.run_dir)
    state = read_json(folder / "job.json")
    server, prompt_id = state["server"], state["prompt_id"]
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        history = api(server + "/history/" + urllib.parse.quote(prompt_id, safe=""))
        if prompt_id not in history:
            time.sleep(3)
            continue
        entry = history[prompt_id]
        write_json(folder / "history.json", entry)
        status = entry.get("status", {})
        if status.get("status_str") == "error":
            raise RuntimeError(f"Generation failed; inspect {folder / 'history.json'}")
        if not status.get("completed"):
            time.sleep(3)
            continue
        files = []
        for node_id, output in entry.get("outputs", {}).items():
            for values in output.values():
                if not isinstance(values, list):
                    continue
                for item in values:
                    if not isinstance(item, dict) or "filename" not in item or item.get("type") != "output":
                        continue
                    if Path(item["filename"]).suffix.lower() not in (".mp4", ".webm", ".mkv"):
                        continue
                    name = Path(item["filename"]).name
                    target = folder / f"{node_id.replace(':', '_')}_{name}"
                    query = urllib.parse.urlencode({k: item[k] for k in ("filename", "subfolder", "type") if k in item})
                    with urllib.request.urlopen(server + "/view?" + query, timeout=300) as response:
                        with target.with_suffix(target.suffix + ".part").open("wb") as f:
                            shutil.copyfileobj(response, f)
                    target.with_suffix(target.suffix + ".part").replace(target)
                    if not target.stat().st_size:
                        raise RuntimeError("Downloaded output is empty")
                    files.append({"path": target.name, "bytes": target.stat().st_size, "sha256": sha(target)})
        if not files:
            raise RuntimeError("Completed history contains no saved video; inspect history.json")
        write_json(folder / "result.json", {"prompt_id": prompt_id, "files": files,
                   "completed_at": datetime.now(timezone.utc).isoformat()})
        print(f"Saved video and metadata: {folder}")
        return
    raise TimeoutError(f"Wait expired. Job may still be running; NOT interrupted or resubmitted. Resume with collect --run-dir {folder}")


def run(args):
    graph, ui, lock = workflow_for(args)
    folder = Path(args.run_dir)
    folder.mkdir(parents=True, exist_ok=False)
    write_json(folder / "prompt.json", graph)
    write_json(folder / "workflow.ui.json", ui)
    write_json(folder / "sources.lock.json", lock)
    image_path = None
    if args.mode == "i2v":
        image_path = Path(args.image) if args.image else BASE / "official" / lock["sample_image"]["name"]
        if not image_path.is_file():
            raise ValueError(f"I2V image missing: {image_path}")
        if not args.image and sha(image_path) != lock["sample_image"]["sha256"]:
            raise ValueError("Official sample image hash mismatch")
        shutil.copy2(image_path, folder / ("input" + image_path.suffix))
    if not args.submit:
        print(f"Dry run: {folder / 'prompt.json'} (no server calls, no generation)")
        return
    server = args.server.rstrip("/")
    if urllib.parse.urlparse(server).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Use localhost or an SSH tunnel for the self-hosted ComfyUI API")
    if image_path:
        remote_name = upload_image(server, image_path)
        for node in graph.values():
            if node["class_type"] == "LoadImage":
                node["inputs"]["image"] = remote_name
    info = api(server + "/object_info")
    validate_nodes(graph, info)
    write_json(folder / "prompt.json", graph)
    client_id = str(uuid.uuid4())
    # Persist the submission intent first. Never auto-retry POST /prompt.
    write_json(folder / "submission.json", {"client_id": client_id, "server": server,
               "started_at": datetime.now(timezone.utc).isoformat()})
    queued = api(server + "/prompt", {"prompt": graph, "client_id": client_id,
                 "extra_data": {"extra_pnginfo": {"source_template_commit": lock["template_commit"]}}})
    write_json(folder / "queue-response.json", queued)
    if queued.get("node_errors") or not queued.get("prompt_id"):
        raise RuntimeError(f"Queue validation failed: {queued}")
    write_json(folder / "job.json", {"server": server, "prompt_id": queued["prompt_id"],
               "client_id": client_id})
    print(f"Queued {queued['prompt_id']}; record: {folder}", flush=True)
    collect(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("refresh", help="Fetch latest official templates + metadata, NOT weights")
    p.add_argument("--template-ref"); p.add_argument("--comfy-ref"); p.set_defaults(func=refresh)
    p = sub.add_parser("official", help="Fetch the pinned official templates + sample image into official/")
    p.set_defaults(func=official)
    p = sub.add_parser("models", help="Print model sizes; download only with --download")
    p.add_argument("--download", action="store_true")
    p.add_argument("--comfy-dir", default=os.environ.get("COMFY_DIR", "/workspace/h3/ComfyUI"))
    p.set_defaults(func=models)
    p = sub.add_parser("run", help="Build API workflow; generation requires --submit")
    p.add_argument("--mode", choices=["t2v", "i2v"], required=True)
    p.add_argument("--image"); p.add_argument("--prompt-file")
    p.add_argument("--width", type=int); p.add_argument("--height", type=int)
    p.add_argument("--seconds", type=float); p.add_argument("--seed", type=int)
    p.add_argument("--server", default="http://127.0.0.1:8188")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--submit", action="store_true")
    p.add_argument("--timeout", type=float, default=1800); p.set_defaults(func=run)
    p = sub.add_parser("collect", help="Wait/download an existing job without resubmitting")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--timeout", type=float, default=1800); p.set_defaults(func=collect)
    args = parser.parse_args()
    try:
        args.func(args)
    except (RuntimeError, ValueError, OSError, KeyError, StopIteration) as e:
        parser.exit(1, f"ERROR: {e}\n")


if __name__ == "__main__":
    main()
